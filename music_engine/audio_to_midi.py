"""
music_engine/audio_to_midi.py
==============================
Converts Suno audio → MIDI via API (no local ML dependencies).

Uses Replicate's piano-transcription model (works on any instrument
despite the name — it's a general polyphonic transcriber).

SETUP:
  Set REPLICATE_API_TOKEN in env.
  Get key at: https://replicate.com/account/api-tokens
  Cost: ~$0.10-0.20 per transcription.

  No pip install needed — uses plain HTTP requests.
"""

import os
import io
import time
import json
import base64
import requests
from typing import Optional, Dict

REPLICATE_BASE = "https://api.replicate.com/v1"
TRANSCRIPTION_MODEL = "bytedance/piano-transcription"
POLL_INTERVAL = 3
MAX_WAIT = 120


def _get_api_key() -> Optional[str]:
    return os.environ.get("REPLICATE_API_TOKEN")


def transcribe_audio_to_midi(
    audio_bytes: bytes,
    bpm: int = 120,
) -> Optional[Dict[str, bytes]]:
    """
    Transcribe Suno audio to MIDI via Replicate API.

    Takes raw audio bytes (MP3/WAV), sends to Replicate's
    transcription model, downloads the resulting MIDI file.

    Returns:
        {"suno_transcription": midi_bytes} or None
    """
    api_key = _get_api_key()
    if not api_key:
        print("[audio_to_midi] No REPLICATE_API_TOKEN — cannot transcribe. Keeping original MIDI.")
        return None

    headers = {
        "Authorization": f"Token {api_key}",
        "Content-Type": "application/json",
        "Prefer": "wait",
    }

    # ── Upload audio as data URI ──
    if audio_bytes[:4] == b"RIFF":
        mime = "audio/wav"
    elif audio_bytes[:3] == b"ID3" or audio_bytes[:2] == b"\xff\xfb":
        mime = "audio/mpeg"
    else:
        mime = "audio/mpeg"

    audio_b64 = base64.b64encode(audio_bytes).decode()
    data_uri = f"data:{mime};base64,{audio_b64}"

    print(f"[audio_to_midi] Transcribing {len(audio_bytes)//1024}KB audio via Replicate...")

    # ── Create prediction ──
    payload = {
        "input": {
            "audio": data_uri,
        }
    }

    try:
        url = f"{REPLICATE_BASE}/models/{TRANSCRIPTION_MODEL}/predictions"
        resp = requests.post(url, headers=headers, json=payload, timeout=120)
        data = resp.json()

        if resp.status_code not in (200, 201):
            print(f"[audio_to_midi] API error {resp.status_code}: {json.dumps(data)[:300]}")
            return None

        status = data.get("status", "")
        if status == "succeeded" and data.get("output"):
            midi_url = _extract_midi_url(data["output"])
            if midi_url:
                return _download_midi(midi_url)

        poll_url = data.get("urls", {}).get("get")
        if not poll_url:
            poll_url = f"{REPLICATE_BASE}/predictions/{data.get('id')}"

        return _poll_and_download(poll_url, headers)

    except requests.exceptions.Timeout:
        print("[audio_to_midi] Request timeout")
        return None
    except Exception as e:
        print(f"[audio_to_midi] Error: {e}")
        return None


def _extract_midi_url(output) -> Optional[str]:
    """Extract MIDI file URL from Replicate output (varies by model)."""
    if isinstance(output, str):
        return output
    elif isinstance(output, list):
        for item in output:
            if isinstance(item, str) and (".mid" in item.lower() or "midi" in item.lower()):
                return item
        return output[0] if output else None
    elif isinstance(output, dict):
        for key in ["midi", "midi_file", "output", "transcription"]:
            if key in output:
                return output[key]
        vals = list(output.values())
        return vals[0] if vals else None
    return None


def _poll_and_download(poll_url: str, headers: dict) -> Optional[Dict[str, bytes]]:
    """Poll Replicate until transcription completes, then download MIDI."""
    start = time.time()
    while time.time() - start < MAX_WAIT:
        try:
            resp = requests.get(poll_url, headers=headers, timeout=30)
            data = resp.json()
            status = data.get("status", "")

            if status == "succeeded":
                midi_url = _extract_midi_url(data.get("output"))
                if midi_url:
                    print(f"[audio_to_midi] Transcription complete")
                    return _download_midi(midi_url)
                print("[audio_to_midi] Succeeded but no MIDI URL in output")
                return None

            elif status in ("failed", "canceled"):
                print(f"[audio_to_midi] Transcription {status}: {data.get('error', '')}")
                return None

            else:
                elapsed = int(time.time() - start)
                print(f"[audio_to_midi] Status: {status} ({elapsed}s)")

        except Exception as e:
            print(f"[audio_to_midi] Poll error: {e}")

        time.sleep(POLL_INTERVAL)

    print(f"[audio_to_midi] Timeout after {MAX_WAIT}s")
    return None


def _download_midi(url: str) -> Optional[Dict[str, bytes]]:
    """Download MIDI file from URL and return in build_song() dict format."""
    try:
        resp = requests.get(url, timeout=60)
        if resp.status_code == 200:
            midi_bytes = resp.content
            print(f"[audio_to_midi] Downloaded MIDI: {len(midi_bytes)//1024}KB")
            return {"suno_transcription": midi_bytes}
        print(f"[audio_to_midi] Download failed: {resp.status_code}")
        return None
    except Exception as e:
        print(f"[audio_to_midi] Download error: {e}")
        return None


def is_available() -> bool:
    """Check if audio-to-MIDI transcription is available (has API key)."""
    return bool(_get_api_key())
