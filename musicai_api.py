"""
musicai_api.py - Lightweight FastAPI wrapper for RC-stable-audio-tools
----------------------------------------------------------------------
Exposes a REST API so FL Studio Piano Roll scripts can trigger audio/MIDI
generation and receive back parsed note data as JSON.

Usage:
    python musicai_api.py

Listens on http://127.0.0.1:7861

Key endpoints:
    GET  /status       - Check if server + model are ready
    GET  /models       - List available models
    POST /load_model   - Load a specific model
    POST /generate     - Generate audio; returns notes as JSON + wav path
    GET  /download/{filename} - Download a generated file
"""

import os
import json
import struct
import threading
import time
import argparse
import tempfile
from pathlib import Path
from typing import Optional, List

# --- Absolute FL Studio user paths (Auto-detected via Windows Shell API) ---
def get_documents_folder():
    import ctypes
    buf = ctypes.create_unicode_buffer(512)
    # 5 = CSIDL_PERSONAL (My Documents)
    ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf)
    return buf.value

DOCS_DIR      = get_documents_folder()
TMP_DIR       = os.path.join(DOCS_DIR, "Image-Line", "FL Studio", "Settings", "Piano roll scripts", "MusicAI_IPC")
REQUEST_FILE  = os.path.join(TMP_DIR, "musicai_request.json")
RESPONSE_FILE = os.path.join(TMP_DIR, "musicai_response.json")
STATUS_FILE   = os.path.join(TMP_DIR, "musicai_status.json")

# Ensure TMP_DIR exists
if not os.path.exists(TMP_DIR):
    os.makedirs(TMP_DIR, exist_ok=True)

# Clean up stale IPC files on server start
for f in [REQUEST_FILE, RESPONSE_FILE]:
    if os.path.exists(f):
        try: os.remove(f)
        except Exception: pass

# --- Graceful imports ---
try:
    import torch
    from stable_audio_tools.models.factory import create_model_from_config_path
    from stable_audio_tools.models.utils import load_ckpt_state_dict
    from stable_audio_tools.inference.generation import generate_diffusion_cond
    import torchaudio
    TORCH_AVAILABLE = True
except ImportError:
    TORCH_AVAILABLE = False
    print("[WARNING] stable_audio_tools not installed. Running in mock mode.")

try:
    from fastapi import FastAPI, HTTPException
    from fastapi.responses import FileResponse
    from pydantic import BaseModel
    import uvicorn
    FASTAPI_AVAILABLE = True
except ImportError:
    FASTAPI_AVAILABLE = False
    print("[ERROR] FastAPI not installed. Run: pip install fastapi uvicorn")

# --- Config ---
CONFIG_PATH = Path(__file__).parent / "config.json"
with open(CONFIG_PATH, "r") as f:
    CONFIG = json.load(f)

MODEL_DIR  = Path(__file__).parent / CONFIG.get("model_directory", "models")
OUTPUT_DIR = Path(__file__).parent / CONFIG.get("output_directory", "generations")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# --- Global state ---
model        = None
model_config = None
sample_rate  = 44100
device       = "cuda" if TORCH_AVAILABLE and torch.cuda.is_available() else "cpu"
model_lock   = threading.Lock()
server_ready = False
last_wav     = ""
last_prompt  = ""


# ===========================================================
#  Pure-Python MIDI parser (no external deps needed)
# ===========================================================
def _read_varlen(data, pos):
    """Read a MIDI variable-length integer. Returns (value, new_pos)."""
    value = 0
    while True:
        byte = data[pos]; pos += 1
        value = (value << 7) | (byte & 0x7F)
        if not (byte & 0x80):
            break
    return value, pos


def parse_midi_to_notes(midi_path: str, target_ppq: int = 96):
    """
    Parse a Standard MIDI File and return a list of note dicts:
        { "number": int, "time_ticks": int, "duration_ticks": int, "velocity_f": float }

    All timing is converted to `target_ppq` (FL Studio's PPQ, passed in at runtime).
    """
    with open(midi_path, "rb") as f:
        data = f.read()

    pos = 0

    # --- Header chunk ---
    assert data[pos:pos+4] == b'MThd', "Not a MIDI file"
    pos += 4
    header_len = struct.unpack(">I", data[pos:pos+4])[0]; pos += 4
    fmt        = struct.unpack(">H", data[pos:pos+2])[0]; pos += 2
    num_tracks = struct.unpack(">H", data[pos:pos+2])[0]; pos += 2
    file_ppq   = struct.unpack(">H", data[pos:pos+2])[0]; pos += 2
    pos += (header_len - 6)  # skip any extra header bytes

    all_notes = []
    tempo = 500000  # default 120 BPM in microseconds

    for track_idx in range(num_tracks):
        if data[pos:pos+4] != b'MTrk':
            break
        pos += 4
        track_len = struct.unpack(">I", data[pos:pos+4])[0]; pos += 4
        track_end = pos + track_len

        tick      = 0
        running   = 0
        pending   = {}   # key: note_num -> (start_tick, velocity)

        while pos < track_end:
            delta, pos = _read_varlen(data, pos)
            tick += delta

            status = data[pos]
            if status & 0x80:
                running = status; pos += 1
            else:
                status = running

            etype = status & 0xF0
            chan  = status & 0x0F

            if etype in (0x80, 0x90):                # note on / note off
                note_num = data[pos]; vel = data[pos+1]; pos += 2
                if etype == 0x90 and vel > 0:
                    pending[note_num] = (tick, vel)
                else:
                    if note_num in pending:
                        start, on_vel = pending.pop(note_num)
                        all_notes.append({
                            "number":         note_num,
                            "time_ticks":     start,
                            "duration_ticks": max(1, tick - start),
                            "velocity_f":     min(1.0, on_vel / 127.0),
                        })
            elif etype == 0xA0:   pos += 2  # aftertouch
            elif etype == 0xB0:   pos += 2  # control change
            elif etype == 0xC0:   pos += 1  # program change
            elif etype == 0xD0:   pos += 1  # channel pressure
            elif etype == 0xE0:   pos += 2  # pitch bend
            elif status == 0xFF:             # meta event
                meta = data[pos]; pos += 1
                meta_len, pos = _read_varlen(data, pos)
                if meta == 0x51 and meta_len == 3:
                    tempo = struct.unpack(">I", b'\x00' + data[pos:pos+3])[0]
                pos += meta_len
            elif status == 0xF0 or status == 0xF7:  # sysex
                sysex_len, pos = _read_varlen(data, pos)
                pos += sysex_len
            else:
                pos += 1

        pos = track_end

    # --- (NEW) CLEANUP & FILTERING ---
    # basic-pitch often returns "noise" (extremely short/quiet notes).
    cleaned = []
    for n in all_notes:
        if n["duration_ticks"] < 10: continue   # Ignore tiny clicks
        if n["velocity_f"] < 0.05:     continue   # Ignore near-silent 
        cleaned.append(n)

    # --- Re-scale timing from file_ppq → target_ppq ---
    if file_ppq != target_ppq:
        scale = target_ppq / file_ppq
        for n in cleaned:
            n["time_ticks"]     = int(round(n["time_ticks"]     * scale))
            n["duration_ticks"] = max(1, int(round(n["duration_ticks"] * scale)))

    return cleaned


# ===========================================================
#  FastAPI app
# ===========================================================
if FASTAPI_AVAILABLE:
    app = FastAPI(
        title="MusicAI API",
        description="API wrapper for RC-stable-audio-tools. Used by FL Studio Piano Roll scripts.",
        version="1.1.0",
    )

    class GenerateRequest(BaseModel):
        prompt:          str
        negative_prompt: Optional[str]  = ""
        seconds_total:   Optional[float] = 30.0
        steps:           Optional[int]   = 100
        cfg_scale:       Optional[float] = 7.0
        bpm:             Optional[int]   = None
        bars:            Optional[int]   = None
        fl_ppq:          Optional[int]   = 96   # FL Studio project PPQ, sent by the script

    class NoteData(BaseModel):
        number:         int
        time_ticks:     int
        duration_ticks: int
        velocity_f:     float

    class GenerateResponse(BaseModel):
        wav_path:    str
        midi_path:   Optional[str] = None
        notes:       List[NoteData] = []
        duration_seconds: float
        prompt_used: str

    # ---- status ----
    @app.get("/status")
    def status():
        return {
            "ready":          server_ready,
            "model_loaded":   model is not None,
            "device":         device,
            "torch_available": TORCH_AVAILABLE,
        }

    # ---- models ----
    @app.get("/models")
    def list_models():
        models = []
        for cfg_file in MODEL_DIR.glob("**/*.json"):
            ckpts = list(cfg_file.parent.glob("*.ckpt")) + \
                    list(cfg_file.parent.glob("*.safetensors"))
            if ckpts:
                models.append({
                    "name":       cfg_file.parent.name,
                    "config":     str(cfg_file),
                    "checkpoint": str(ckpts[0]),
                })
        return {"models": models}

    # ---- load model ----
    @app.post("/load_model")
    def load_model(config_path: str, ckpt_path: str):
        global model, model_config, sample_rate, server_ready
        try:
            with open(config_path) as f:
                cfg = json.load(f)
            m = create_model_from_config_path(config_path)
            m.load_state_dict(load_ckpt_state_dict(ckpt_path))
            model        = m.to(device)
            model_config = cfg
            sample_rate  = cfg.get("sample_rate", 44100)
            server_ready = True
            return {"message": "Model loaded.", "sample_rate": sample_rate}
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    # ---- generate ----
    @app.post("/generate", response_model=GenerateResponse)
    def generate(req: GenerateRequest):
        global model, model_config, sample_rate, server_ready

        if not TORCH_AVAILABLE:
            raise HTTPException(503, "PyTorch / stable_audio_tools not available.")
        if model is None:
            raise HTTPException(503, "No model loaded.")

        fl_ppq = req.fl_ppq or 96

        # Build prompt
        prompt = req.prompt.strip()
        if req.bpm and req.bars:
            prompt = f"{req.bpm} BPM, {req.bars} bars, {prompt}"
        elif req.bpm:
            prompt = f"{req.bpm} BPM, {prompt}"

        with model_lock:
            try:
                output = generate_diffusion_cond(
                    model,
                    steps=req.steps,
                    cfg_scale=req.cfg_scale,
                    conditioning=[{
                        "prompt":        prompt,
                        "seconds_start": 0,
                        "seconds_total": req.seconds_total,
                    }],
                    sample_size=int(sample_rate * req.seconds_total),
                    sigma_min=0.3,
                    sigma_max=500,
                    sampler_type="dpmpp-3m-sde",
                    device=device,
                )
                output = output.to(torch.float32).div(
                    torch.max(torch.abs(output))).clamp(-1, 1)

                ts       = int(time.time())
                wav_path = OUTPUT_DIR / f"fl_gen_{ts}.wav"
                torchaudio.save(str(wav_path), output.squeeze(0).cpu(), sample_rate)

                # MIDI via basic_pitch
                midi_path = None
                notes_list = []
                try:
                    from basic_pitch.inference import predict_and_save
                    predict_and_save(
                        [str(wav_path)], str(OUTPUT_DIR),
                        True, False, False, False
                    )
                    candidates = list(OUTPUT_DIR.glob(f"fl_gen_{ts}_basic_pitch.mid"))
                    if candidates:
                        midi_path  = str(candidates[0])
                        notes_list = parse_midi_to_notes(midi_path, target_ppq=fl_ppq)
                except Exception as bp_err:
                    print(f"[MIDI] basic_pitch error: {bp_err}")

                return GenerateResponse(
                    wav_path=str(wav_path),
                    midi_path=midi_path,
                    notes=[NoteData(**n) for n in notes_list],
                    duration_seconds=req.seconds_total,
                    prompt_used=prompt,
                )
            except Exception as e:
                raise HTTPException(500, str(e))

    # ---- download ----
    @app.get("/download/{filename}")
    def download_file(filename: str):
        fp = OUTPUT_DIR / filename
        if not fp.exists():
            raise HTTPException(404, "File not found.")
        return FileResponse(str(fp))


# ===========================================================
#  File-based IPC — status writer
# ===========================================================
def _write_status_loop():
    """Write a status JSON every 5 s so the pyscript can check readiness."""
    while True:
        try:
            status = {
                "ready":        server_ready,
                "model_loaded": model is not None,
                "device":       device,
                "last_wav":     last_wav,
                "last_prompt":  last_prompt,
            }
            tmp = STATUS_FILE + ".tmp"
            with open(tmp, "w") as f:
                json.dump(status, f)
            os.replace(tmp, STATUS_FILE)   # atomic replace
        except Exception:
            pass
        time.sleep(5)


# ===========================================================
#  File-based IPC — request watcher
# ===========================================================
def _generate_from_dict(req: dict) -> dict:
    """Run generation from a plain dict, return a plain dict result."""
    if not TORCH_AVAILABLE or model is None:
        return {"error": "Model not loaded or PyTorch unavailable."}

    fl_ppq        = req.get("fl_ppq", 96)
    prompt        = req.get("prompt", "").strip()
    neg_prompt    = req.get("negative_prompt", "").strip()
    seconds_total = float(req.get("seconds_total", 30.0))
    steps         = int(req.get("steps", 100))
    cfg_scale     = float(req.get("cfg_scale", 7.0))
    bpm           = req.get("bpm")
    bars          = req.get("bars")
    seed          = int(req.get("seed", -1))

    if seed == -1:
        seed = torch.randint(0, 1000000, (1,)).item()
    torch.manual_seed(seed)

    if bpm and bars:
        prompt = f"{bpm} BPM, {bars} bars, {prompt}"
    elif bpm:
        prompt = f"{bpm} BPM, {prompt}"

    with model_lock:
        try:
            output = generate_diffusion_cond(
                model,
                steps=steps,
                cfg_scale=cfg_scale,
                conditioning=[{
                    "prompt":        prompt,
                    "seconds_start": 0,
                    "seconds_total": seconds_total,
                }],
                negative_conditioning=[{
                    "prompt":        neg_prompt,
                    "seconds_start": 0,
                    "seconds_total": seconds_total,
                }] if neg_prompt else None,
                sample_size=int(sample_rate * seconds_total),
                sigma_min=0.3,
                sigma_max=500,
                sampler_type="dpmpp-3m-sde",
                device=device,
            )
            output = output.to(torch.float32).div(
                torch.max(torch.abs(output))).clamp(-1, 1)

            ts       = int(time.time())
            wav_path = OUTPUT_DIR / f"fl_gen_{ts}.wav"
            torchaudio.save(str(wav_path), output.squeeze(0).cpu(), sample_rate)

            midi_path  = None
            notes_list = []
            try:
                from basic_pitch.inference import predict_and_save, ICASSP_2022_MODEL_PATH
                predict_and_save(
                    [str(wav_path)], str(OUTPUT_DIR),
                    True, False, False, False,
                    ICASSP_2022_MODEL_PATH
                )
                ts = int(time.time())   # refresh TS check for output file
                candidates = list(OUTPUT_DIR.glob(f"*_basic_pitch.mid"))
                # Filter to find the most recent matching one
                if candidates:
                    candidates.sort(key=os.path.getmtime, reverse=True)
                    midi_path  = str(candidates[0])
                    notes_list = parse_midi_to_notes(midi_path, target_ppq=fl_ppq)
            except Exception as bp_err:
                print(f"[MIDI] basic_pitch: {bp_err}")

            result = {
                "wav_path":         str(wav_path),
                "midi_path":        midi_path,
                "notes":            notes_list,
                "duration_seconds": seconds_total,
                "prompt_used":      prompt,
            }
            global last_wav, last_prompt
            last_wav    = str(wav_path)
            last_prompt = prompt
            return result
        except Exception as e:
            return {"error": str(e)}


def _file_watcher_loop():
    """Poll for a request file, process it, and write a response file."""
    print("[FILE-WATCHER] Watching for FL Studio requests...")
    while True:
        time.sleep(1)
        if not os.path.exists(REQUEST_FILE):
            continue
        if not server_ready or model is None:
            continue
        try:
            with open(REQUEST_FILE, "r") as f:
                req = json.load(f)
            os.remove(REQUEST_FILE)
        except Exception:
            continue

        print(f"[FILE-WATCHER] Got request: {req.get('prompt', '')[:60]}")
        result = _generate_from_dict(req)

        tmp = RESPONSE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(result, f)
        os.replace(tmp, RESPONSE_FILE)   # atomic so script reads a complete file
        print("[FILE-WATCHER] Response written.")


# ===========================================================
#  Auto-load first available model on start
# ===========================================================
def auto_load_first_model():
    global model, model_config, sample_rate, server_ready
    if not TORCH_AVAILABLE:
        server_ready = True
        return
    time.sleep(1.5)
    for cfg_file in MODEL_DIR.glob("**/*.json"):
        ckpts = list(cfg_file.parent.glob("*.ckpt")) + \
                list(cfg_file.parent.glob("*.safetensors"))
        if ckpts:
            print(f"[AUTO-LOAD] Loading: {ckpts[0]}")
            try:
                with open(str(cfg_file)) as f:
                    cfg = json.load(f)
                m = create_model_from_config_path(str(cfg_file))
                m.load_state_dict(load_ckpt_state_dict(str(ckpts[0])))
                model        = m.to(device)
                model_config = cfg
                sample_rate  = cfg.get("sample_rate", 44100)
                server_ready = True
                print(f"[AUTO-LOAD] Ready! sample_rate={sample_rate}")
            except Exception as e:
                print(f"[AUTO-LOAD] Failed: {e}")
            return
    print("[AUTO-LOAD] No models found in models/ folder.")
    server_ready = True


if __name__ == "__main__":
    if not FASTAPI_AVAILABLE:
        print("Install: pip install fastapi uvicorn")
        exit(1)

    parser = argparse.ArgumentParser()
    parser.add_argument("--host",         default="127.0.0.1")
    parser.add_argument("--port",  type=int, default=7861)
    parser.add_argument("--no-auto-load", action="store_true")
    args = parser.parse_args()

    # Start background threads
    if not args.no_auto_load:
        threading.Thread(target=auto_load_first_model, daemon=True).start()
    threading.Thread(target=_write_status_loop, daemon=True).start()
    threading.Thread(target=_file_watcher_loop, daemon=True).start()

    print(f"\n🎵  MusicAI API  →  http://{args.host}:{args.port}")
    print(f"    File IPC    →  {STATUS_FILE}\n")
    uvicorn.run(app, host=args.host, port=args.port)
