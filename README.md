# KITT Local

KITT is a Windows desktop assistant with local Ollama chat, push-to-talk, a custom "Hey KITT" wake word, and an optional phone companion.

## Run on another Windows PC

1. Sign in to GitHub and download this repository using **Code → Download ZIP**, then extract it. You can also clone it with GitHub Desktop.
2. Install Python 3.12 with the Windows Python launcher and install Ollama for Windows. Start Ollama.
3. Open PowerShell in the extracted or cloned folder and run the following commands.

   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   .\.venv\Scripts\python.exe -c "from openwakeword.utils import download_models; download_models()"
   ollama pull qwen3:4b-instruct
   ```

4. Double-click **Start KITT Local.cmd** and click **Check local setup**. Choose your microphone in **Settings**. The first transcription downloads the English Whisper model.

For camera descriptions, run `ollama pull qwen2.5vl:3b`. For spoken replies, enter your ElevenLabs key and voice ID in **Settings** on each PC. Saved memories, settings, and phone pairings stay on the PC where you create them. The optional **Open Com-link** button requires a separate Com-link desktop client.

The [setup guide](SETUP.txt) covers wake-word listening, phone pairing, tray controls, and troubleshooting.
