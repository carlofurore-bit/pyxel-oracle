"""
music_engine/audio_render.py  (v2 - reliable render pipeline)
"""
import io, json, subprocess, tempfile, shutil
from pathlib import Path
from typing import Dict, Optional


def _load_config() -> Dict:
    config_path = Path(__file__).parent / "fluidsynth_config.json"
    if config_path.exists():
        return json.loads(config_path.read_text())
    return {
        "fluidsynth_exe": shutil.which("fluidsynth") or "fluidsynth",
        "soundfont": "C:/root/soundfonts/GeneralUser_GS.sf2",
    }


def render_song(midi_files: Dict[str, bytes], bpm: int = 120,
                output_format: str = "mp3") -> Optional[bytes]:
    """
    Render each instrument MIDI to WAV via FluidSynth,
    then mix all WAVs to a single MP3 via ffmpeg.
    """
    config = _load_config()
    fluidsynth_exe = config.get("fluidsynth_exe", "fluidsynth")
    soundfont = config.get("soundfont", "")

    if not Path(soundfont).exists():
        raise FileNotFoundError(f"SoundFont not found: {soundfont}")

    # Get non-meta instruments
    instruments = {k: v for k, v in midi_files.items()
                   if k != "_meta" and isinstance(v, bytes)}
    if not instruments:
        return None

    ffmpeg = shutil.which("ffmpeg")

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        wav_files = []

        for instrument, midi_bytes in instruments.items():
            midi_path = tmp / f"{instrument}.mid"
            wav_path = tmp / f"{instrument}.wav"
            midi_path.write_bytes(midi_bytes)

            cmd = [
                fluidsynth_exe,
                "-ni",
                "-F", str(wav_path),
                "-r", "44100",
                "-g", "0.8",
                soundfont,
                str(midi_path),
            ]
            result = subprocess.run(cmd, capture_output=True, timeout=60)
            if wav_path.exists() and wav_path.stat().st_size > 1000:
                wav_files.append(str(wav_path))
                print(f"[Audio] Rendered {instrument}: {wav_path.stat().st_size//1024}KB")
            else:
                print(f"[Audio] {instrument} render failed: {result.stderr[:200]}")

        if not wav_files:
            return None

        # Mix all WAVs together with ffmpeg
        output_path = tmp / ("song.mp3" if ffmpeg else "song.wav")

        if ffmpeg and len(wav_files) > 1:
            # Mix multiple WAVs
            filter_inputs = "".join(f"[{i}:a]" for i in range(len(wav_files)))
            filter_complex = f"{filter_inputs}amix=inputs={len(wav_files)}:duration=longest:normalize=0[aout]"
            mix_cmd = [ffmpeg, "-y"]
            for wf in wav_files:
                mix_cmd += ["-i", wf]
            mix_cmd += [
                "-filter_complex", filter_complex,
                "-map", "[aout]",
                "-codec:a", "libmp3lame",
                "-qscale:a", "3",
                "-ar", "44100",
                str(output_path),
            ]
            subprocess.run(mix_cmd, capture_output=True, timeout=60)

        elif ffmpeg and len(wav_files) == 1:
            # Single WAV → MP3
            mix_cmd = [ffmpeg, "-y", "-i", wav_files[0],
                       "-codec:a", "libmp3lame", "-qscale:a", "3",
                       str(output_path)]
            subprocess.run(mix_cmd, capture_output=True, timeout=60)

        else:
            # No ffmpeg — just return first WAV
            output_path = tmp / "song.wav"
            shutil.copy(wav_files[0], output_path)

        if output_path.exists() and output_path.stat().st_size > 1000:
            print(f"[Audio] Final output: {output_path.stat().st_size//1024}KB")
            return output_path.read_bytes()

        return None
