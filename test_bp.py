from basic_pitch.inference import predict_and_save, ICASSP_2022_MODEL_PATH
import os

wav = r"f:\Software Developement\musicai\RC-stable-audio-tools\generations\fl_gen_1774488300.wav"
out_dir = r"f:\Software Developement\musicai\RC-stable-audio-tools\generations"

try:
    predict_and_save([wav], out_dir, True, False, False, False, ICASSP_2022_MODEL_PATH)
    print("Success with ICASSP model!")
except Exception as e:
    print(f"Error: {e}")
