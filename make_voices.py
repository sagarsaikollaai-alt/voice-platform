"""Records the voice clips for the website with your own ElevenLabs account.

Uses about 500 credits. Run: python make_voices.py
"""

import os
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

load_dotenv()
CLIPS = [
    ("1 English, answering a clinic's phone", "EXAVITQu4vr4xnSDxMaL", "Hello, thanks for calling! I'm Sara, the clinic's AI assistant. I have nine thirty or quarter past eleven tomorrow. Which one works for you?"),
    ("2 Spanish, booking a haircut", "cgSgspJ2msm6clMCkdW9", "¡Hola! Soy Maya, la asistente de IA del salón. Tengo un hueco el sábado a las dos. ¿Te lo reservo?"),
    ("3 Hindi, calling a new lead", "iP95p4xoKVk53GoZ742B", "नमस्ते! मैं एआई असिस्टेंट बोल रहा हूँ। आपने फ्लैट के बारे में पूछा था। क्या अभी बात करने का समय है?"),
]

key = os.environ.get("ELEVEN_API_KEY")
if not key:
    sys.exit("Add ELEVEN_API_KEY to .env first.")
folder = Path(__file__).parent / "web" / "static" / "voices"
folder.mkdir(exist_ok=True)
base = os.environ.get("ELEVEN_BASE_URL") or "https://api.elevenlabs.io/v1"
for name, voice, text in CLIPS:
    r = httpx.post(f"{base}/text-to-speech/{voice}", headers={"xi-api-key": key}, json={"text": text, "model_id": "eleven_flash_v2_5"}, timeout=60)
    if r.is_error:
        sys.exit(f"ElevenLabs refused ({r.status_code}): {r.text[:300]}")
    (folder / f"{name}.mp3").write_bytes(r.content)
    print("Recorded:", name)
