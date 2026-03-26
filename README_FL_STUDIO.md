<p align="center">
  <img src="logo.png" width="400" alt="MusicAI Logo">
</p>

# 🎹 MusicAI - FL Studio Integration Guide

This guide describes how to set up the **MusicAI Piano Roll Generator** for use within FL Studio.

---

## 🚀 Setup Instructions

### 1. Requirements
*   **FL Studio 21.1+** (Piano Roll scripting support).
*   **Python 3.10** (Recommended).
*   **NVIDIA GPU (CUDA)** with at least 8GB VRAM for high-speed generation.

### 2. Python Environment
Create a virtual environment and install the core dependencies:
```powershell
# Create venv
python -m venv venv

# Activate (Windows)
.\venv\Scripts\activate

# Install with CUDA 11.8 (Choose the version matching your driver)
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu118

# Install dependencies
pip install fastapi uvicorn basic-pitch x-transformers 

# Install local repo in edit mode
pip install -e .
```

### 3. Install the Piano Roll Script
Copy the following file into your FL Studio user data folder:
- **File**: [`musicai_generator.pyscript`](./musicai_generator.pyscript)
- **Destination**: `%USERPROFILE%\Documents\Image-Line\FL Studio\Settings\Piano roll scripts\`

*(Note: If you have relocated your Documents folder to a different drive (e.g., F:), copy it there instead!)*

### 4. Running the Tool
1.  **Start the Worker Server (Backend)**:
    - Run the batch file: [`launch_api_server.bat`](./launch_api_server.bat)
    - Keep this window open. It will load the AI model into your GPU memory.
2.  **Using it in FL Studio**:
    - Open any MIDI pattern in the **Piano Roll**.
    - Click the **Script Icon** (top bar) or press `Alt + S`.
    - Select **MusicAI Generator**.
    - Type your prompt and click **Accept**.

---

## 🛠️ Components Table

| Component | Role | Location |
|---|---|---|
| `musicai_api.py` | The GPU worker server. Watches for file-based communication. | Root Folder |
| `musicai_generator.pyscript` | The FL Studio UI. Communicates with the server. | FL Settings Folder |
| `MusicAI_IPC/` | Shared temp folder (Requests / Status Heartbeat). | Auto-created |
| `generations/` | Folder where generated audio (.wav) is saved. | Root Folder |

---

## ⚠️ Important for Git Contributors
-   **DO NOT** commit model weights (.ckpt / .safetensors). These go in the `models/` directory. Provide links for others to download.
-   **DO NOT** commit the local `MusicAI_IPC/` folder or generated files in `generations/`. The `.gitignore` provided handles this.
-   **Code-Change Principle**: If you contribute to the `.pyscript`, ensure you maintain the **file-based communication** logic, as FL Studio blocks network sockets for security.
