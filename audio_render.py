"""
music_engine/audio_render.py
============================
Merges per-instrument MIDI files into a single multi-track MIDI,
then renders to MP3 via FluidSynth + the GeneralUser GS SoundFont.

Requires: FluidSynth installed, midiutil, ffmpeg (for wav→mp3)
ffmpeg is bundled in many Python installs; fallback returns WAV.
"""

import io
import json
import subprocess
import tempfile
import shutil
from pathlib import Path
from typing import Dict, Optional

try:
    from midiutil import MIDIFile
    MIDI_AVAILABLE = True
except ImportError:
    MIDI_AVAILABLE = False


def _load_config() -> Dict:
    """Load FluidSynth paths from config file."""
    config_path = Path(__file__).parent / "fluidsynth_config.json"
    if config_path.exists():
        return json.loads(config_path.read_text())
    # Fallback: search PATH
    fluidsynth = shutil.which("fluidsynth")
    return {
        "fluidsynth_exe": fluidsynth or "fluidsynth",
        "soundfont": "C:/root/soundfonts/GeneralUser_GS.sf2",
    }


def merge_midi_files(midi_files: Dict[str, bytes], bpm: int = 120) -> bytes:
    """
    Merge per-instrument MIDI byte dicts into a single multi-track MIDI.
    Each instrument gets its own track/channel.
    Returns merged MIDI as bytes.
    """
    from midiutil import MIDIFile
    import struct

    # We'll write a type-1 MIDI (multiple tracks) manually using midiutil
    # Count non-drum, non-meta instruments
    instruments = [(name, data) for name, data in midi_files.items()
                   if name != "_meta" and isinstance(data, bytes)]

    if not instruments:
        return b""

    num_tracks = len(instruments)
    merged = MIDIFile(num_tracks, deinterleave=False)

    for track_idx, (instrument, midi_bytes) in enumerate(instruments):
        merged.addTempo(track_idx, 0, bpm)
        merged.addTrackName(track_idx, 0, instrument)

        # Parse the MIDI bytes to extract note events
        # We use a minimal MIDI parser to extract note on/off events
        events = _parse_midi_notes(midi_bytes)

        channel = 9 if instrument == "drums" else (track_idx % 9)
        if channel == 9 and instrument != "drums":
            channel = (track_idx % 8) + 10  # avoid channel 10 for non-drums

        for time, pitch, duration, velocity in events:
            try:
                merged.addNote(track_idx, channel, pitch, time, duration, velocity)
            except Exception:
                pass

    buf = io.BytesIO()
    merged.writeFile(buf)
    return buf.getvalue()


def _parse_midi_notes(midi_bytes: bytes):
    """
    Minimal MIDI parser — extracts (time_beats, pitch, duration, velocity) tuples.
    Handles type-0 single-track MIDI files produced by midiutil.
    """
    import struct

    events = []
    pos = 0
    data = midi_bytes

    def read_bytes(n):
        nonlocal pos
        val = data[pos:pos+n]
        pos += n
        return val

    def read_int(n):
        return int.from_bytes(read_bytes(n), 'big')

    def read_varlen():
        nonlocal pos
        val = 0
        while True:
            b = data[pos]; pos += 1
            val = (val << 7) | (b & 0x7F)
            if not (b & 0x80):
                break
        return val

    # Parse header
    if data[:4] != b'MThd':
        return events

    read_bytes(4)  # MThd
    read_int(4)    # header length
    fmt = read_int(2)
    num_tracks = read_int(2)
    ticks_per_beat = read_int(2)

    # Parse first track
    if data[pos:pos+4] != b'MTrk':
        return events

    read_bytes(4)  # MTrk
    track_len = read_int(4)
    track_end = pos + track_len

    current_tick = 0
    note_on_times = {}  # pitch -> tick
    tempo = 500000  # default 120 BPM

    while pos < track_end:
        delta = read_varlen()
        current_tick += delta

        if pos >= track_end:
            break

        status = data[pos]

        if status == 0xFF:  # meta event
            pos += 1
            meta_type = data[pos]; pos += 1
            meta_len = read_varlen()
            if meta_type == 0x51 and meta_len == 3:  # tempo
                tempo = int.from_bytes(data[pos:pos+3], 'big')
            pos += meta_len
        elif status == 0xF0 or status == 0xF7:  # sysex
            pos += 1
            sysex_len = read_varlen()
            pos += sysex_len
        else:
            pos += 1
            cmd = status & 0xF0
            # ch = status & 0x0F

            if cmd == 0x90:  # note on
                pitch = data[pos]; pos += 1
                velocity = data[pos]; pos += 1
                if velocity > 0:
                    note_on_times[pitch] = (current_tick, velocity)
                else:  # velocity=0 means note off
                    if pitch in note_on_times:
                        start_tick, vel = note_on_times.pop(pitch)
                        duration_ticks = current_tick - start_tick
                        time_beats = start_tick / ticks_per_beat
                        dur_beats = max(0.1, duration_ticks / ticks_per_beat)
                        events.append((time_beats, pitch, dur_beats, vel))

            elif cmd == 0x80:  # note off
                pitch = data[pos]; pos += 1
                pos += 1  # velocity
                if pitch in note_on_times:
                    start_tick, vel = note_on_times.pop(pitch)
                    duration_ticks = current_tick - start_tick
                    time_beats = start_tick / ticks_per_beat
                    dur_beats = max(0.1, duration_ticks / ticks_per_beat)
                    events.append((time_beats, pitch, dur_beats, vel))

            elif cmd in (0xA0, 0xB0, 0xE0):  # aftertouch, CC, pitch bend
                pos += 2
            elif cmd in (0xC0, 0xD0):  # program change, channel pressure
                pos += 1

    return events


def render_to_audio(midi_bytes: bytes, output_format: str = "mp3") -> Optional[bytes]:
    """
    Render MIDI bytes to audio using FluidSynth.
    Returns audio bytes (MP3 or WAV) or None on failure.
    """
    config = _load_config()
    fluidsynth_exe = config.get("fluidsynth_exe", "fluidsynth")
    soundfont = config.get("soundfont", "")

    if not soundfont or not Path(soundfont).exists():
        raise FileNotFoundError(
            f"SoundFont not found at {soundfont}. "
            "Run install_fluidsynth.py first."
        )

    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)
        midi_path = tmpdir / "song.mid"
        wav_path = tmpdir / "song.wav"
        mp3_path = tmpdir / "song.mp3"

        midi_path.write_bytes(midi_bytes)

        # Render MIDI → WAV via FluidSynth
        cmd = [
            fluidsynth_exe,
            "-ni",           # non-interactive
            "-F", str(wav_path),  # output file
            "-r", "44100",   # sample rate
            "-g", "1.0",     # gain
            soundfont,
            str(midi_path),
        ]

        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if not wav_path.exists():
            raise RuntimeError(
                f"FluidSynth failed: {result.stderr[:500]}"
            )

        if output_format == "wav":
            return wav_path.read_bytes()

        # Convert WAV → MP3 via ffmpeg
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            mp3_cmd = [
                ffmpeg, "-y",
                "-i", str(wav_path),
                "-codec:a", "libmp3lame",
                "-qscale:a", "4",    # ~128kbps VBR
                "-ar", "44100",
                str(mp3_path),
            ]
            subprocess.run(mp3_cmd, capture_output=True, timeout=60)
            if mp3_path.exists():
                return mp3_path.read_bytes()

        # ffmpeg not available — return WAV
        return wav_path.read_bytes()


def render_song(midi_files: Dict[str, bytes], bpm: int = 120,
                output_format: str = "mp3") -> Optional[bytes]:
    """
    Full pipeline: merge per-instrument MIDIs → render to audio.
    This is the main entry point called by the API endpoint.
    """
    merged = merge_midi_files(midi_files, bpm)
    if not merged:
        return None
    return render_to_audio(merged, output_format)
