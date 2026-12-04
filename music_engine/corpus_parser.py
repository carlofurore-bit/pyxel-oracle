"""
music_engine/corpus_parser.py
==============================
Downloads the Lakh MIDI clean subset (~3GB), parses chord progressions,
and builds a bigram transition matrix per genre.

The output replaces the hand-coded HARMONIC_GRAPH in theory.py with
empirically learned transitions from real music.

Theoretical basis:
  - First-order Markov: P(chord_n | chord_n-1)
  - Second-order Markov (bigram): P(chord_n | chord_n-2, chord_n-1)
  - We estimate both and store both in the learned_transitions.json

Usage:
  python -m music_engine.corpus_parser --genres rock eurobeat jazz
  python -m music_engine.corpus_parser --midi_dir C:/my_midis --genres rock

Dependencies:
  uv pip install pretty_midi numpy
"""

import argparse
import json
import os
import random
import tarfile
import urllib.request
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Chromatic note names
NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# Genre tags in Lakh metadata that map to our genres
GENRE_KEYWORDS = {
    "rock":      ["rock", "hard rock", "punk", "alternative", "grunge", "metal"],
    "country":   ["country", "bluegrass", "folk", "americana"],
    "anime":     ["anime", "j-pop", "jpop", "japanese", "otaku"],
    "eurobeat":  ["eurobeat", "eurodance", "euro", "dance", "italo"],
    "jazz":      ["jazz", "bebop", "swing", "blues"],
    "classical": ["classical", "orchestral", "baroque", "romantic", "symphony"],
    "funk":      ["funk", "soul", "r&b", "groove", "motown"],
}

# Lakh clean MIDI subset (~500MB, genre-tagged, manageable size)
CLEAN_MIDI_URL = "http://hog.ee.columbia.edu/craffel/lmd/clean_midi.tar.gz"
# Genre labels JSON (Gracenote API, for clean_midi)
GENRE_LABELS_URL = "https://gist.githubusercontent.com/naotokui/3a441962a0d427c6c3a49431c34a1666/raw/lakh_clean_midi_genres.json"


def download_file(url: str, dest: Path, label: str):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        print(f"  ✓ {label} already downloaded")
        return

    print(f"  Downloading {label}...")
    def progress(block, block_size, total):
        if total > 0:
            pct = min(100, block * block_size * 100 // total)
            print(f"\r    {pct}% ({block*block_size//1024//1024}MB)", end="", flush=True)

    urllib.request.urlretrieve(url, dest, progress)
    print(f"\r  ✓ Downloaded {dest.stat().st_size//1024//1024}MB")


def _safe_name(name: str) -> str:
    """Replace Windows-invalid filename characters."""
    import re
    # Invalid on Windows: \ / : * ? " < > |
    name = re.sub(r'[\/:*?"<>|]', '_', name)
    return name


def extract_tar(tar_path: Path, dest_dir: Path):
    if dest_dir.exists() and any(dest_dir.iterdir()):
        print(f"  ✓ Already extracted to {dest_dir}")
        return
    dest_dir.mkdir(parents=True, exist_ok=True)
    print(f"  Extracting {tar_path.name} (sanitizing Windows filenames)...")
    import io
    skipped = 0
    extracted = 0
    with tarfile.open(tar_path, "r:gz") as tf:
        for member in tf.getmembers():
            # Sanitize each path component
            parts = Path(member.name).parts
            safe_parts = [_safe_name(p) for p in parts]
            member.name = str(Path(*safe_parts)) if safe_parts else member.name
            try:
                tf.extract(member, dest_dir, filter="data")
                extracted += 1
            except Exception:
                try:
                    tf.extract(member, dest_dir)
                    extracted += 1
                except Exception:
                    skipped += 1
    print(f"  ✓ Extracted {extracted} files ({skipped} skipped)")


def pitch_to_chord_name(root_pitch: int, quality: str) -> str:
    """Convert MIDI root pitch + quality string to chord name."""
    return f"{NOTE_NAMES[root_pitch % 12]} {quality}"


def detect_chord_from_notes(pitches: List[int]) -> Optional[str]:
    """
    Detect chord quality from a set of simultaneous MIDI pitches.
    Returns chord name like "C min" or "G maj", or None if ambiguous.
    Simple rule-based detection on pitch class sets.
    """
    if len(pitches) < 2:
        return None

    # Get pitch classes
    pcs = sorted(set(p % 12 for p in pitches))
    if len(pcs) < 2:
        return None

    # Try every possible root
    best_match = None
    best_score = 0

    chord_templates = {
        "maj":  [0, 4, 7],
        "min":  [0, 3, 7],
        "dom7": [0, 4, 7, 10],
        "maj7": [0, 4, 7, 11],
        "min7": [0, 3, 7, 10],
        "dim":  [0, 3, 6],
        "aug":  [0, 4, 8],
        "sus4": [0, 5, 7],
    }

    for root in range(12):
        for quality, template in chord_templates.items():
            template_pcs = set((root + t) % 12 for t in template)
            overlap = len(template_pcs & set(pcs))
            score = overlap / max(len(template_pcs), len(pcs))
            if score > best_score and score >= 0.6:
                best_score = score
                best_match = pitch_to_chord_name(root, quality)

    return best_match


def parse_midi_to_chords(midi_path: Path,
                          window_size: float = 1.0) -> List[str]:
    """
    Parse a MIDI file and extract a sequence of chord names.
    Uses a sliding window of `window_size` beats.
    Returns list of chord names (may have duplicates for sustained chords).
    """
    try:
        import pretty_midi
        midi = pretty_midi.PrettyMIDI(str(midi_path))
    except Exception:
        return []

    end_time = midi.get_end_time()
    if end_time < 4.0:
        return []

    chords = []
    t = 0.0
    while t < end_time:
        # Collect all pitches sounding in this window
        pitches = []
        for instrument in midi.instruments:
            if instrument.is_drum:
                continue
            for note in instrument.notes:
                if note.start < t + window_size and note.end > t:
                    pitches.append(note.pitch)
        if pitches:
            chord = detect_chord_from_notes(pitches)
            if chord:
                chords.append(chord)
        t += window_size

    return chords


def build_transition_matrix(chord_sequences: List[List[str]]) -> Dict:
    """
    Build first-order and second-order Markov transition matrices.

    First-order: { "C min": { "F min": 15, "Ab maj": 12, ... } }
    Second-order: { "C min|F min": { "G maj": 8, ... } }

    Raw counts, not probabilities — normalise at generation time.
    """
    first_order = defaultdict(lambda: defaultdict(int))
    second_order = defaultdict(lambda: defaultdict(int))

    for seq in chord_sequences:
        # Remove consecutive duplicates (sustained chords)
        deduped = []
        for c in seq:
            if not deduped or c != deduped[-1]:
                deduped.append(c)

        for i in range(len(deduped) - 1):
            first_order[deduped[i]][deduped[i+1]] += 1

        for i in range(len(deduped) - 2):
            bigram_key = f"{deduped[i]}|{deduped[i+1]}"
            second_order[bigram_key][deduped[i+2]] += 1

    # Convert to regular dicts for JSON serialisation
    return {
        "first_order": {k: dict(v) for k, v in first_order.items()},
        "second_order": {k: dict(v) for k, v in second_order.items()},
    }


def assign_genre(filename: str, genre_labels: Dict) -> Optional[str]:
    """
    Assign genre by analysing MIDI content: tempo, instrument programs, key.
    Falls back to filename keywords.
    """
    try:
        import pretty_midi
        midi = pretty_midi.PrettyMIDI(filename)
        tempo = midi.estimate_tempo()
        programs = [i.program for i in midi.instruments if not i.is_drum]
        has_drums = any(i.is_drum for i in midi.instruments)

        # Instrument program ranges (GM standard)
        has_guitar   = any(24 <= p <= 31 for p in programs)
        has_piano    = any(0  <= p <= 7  for p in programs)
        has_strings  = any(40 <= p <= 51 for p in programs)
        has_brass    = any(56 <= p <= 67 for p in programs)
        has_synth    = any(80 <= p <= 103 for p in programs)
        has_organ    = any(16 <= p <= 23 for p in programs)

        # Heuristic assignment
        if has_synth and tempo > 140:
            return "eurobeat"
        if has_guitar and has_organ and 85 <= tempo <= 130:
            return "funk"
        if has_guitar and has_drums and 120 <= tempo <= 200:
            return "rock"
        if has_brass and has_piano and 80 <= tempo <= 160:
            return "jazz"
        if has_strings and not has_drums and tempo < 160:
            return "classical"
        if has_guitar and tempo < 120:
            return "country"
        if has_synth and has_strings:
            return "anime"

    except Exception:
        pass

    # Fallback: keyword in filename/path
    name_lower = str(filename).lower()
    for our_genre, keywords in GENRE_KEYWORDS.items():
        if any(kw in name_lower for kw in keywords):
            return our_genre

    return None


def main(genres: List[str], midi_dir: Optional[Path], data_dir: Path,
         max_files_per_genre: int = 500):
    """
    Main corpus parsing pipeline.
    """
    print("\n=== Pyxel Oracle Corpus Parser ===\n")

    # ── Step 1: Get MIDI files ─────────────────────────────────────────────────
    if midi_dir and midi_dir.exists():
        print(f"Using provided MIDI directory: {midi_dir}")
        midi_files = list(midi_dir.rglob("*.mid")) + list(midi_dir.rglob("*.midi"))
        print(f"  Found {len(midi_files)} MIDI files")
        genre_labels = {}  # No labels for custom dir
    else:
        print("Step 1: Download Lakh clean MIDI subset")
        tar_path = data_dir / "clean_midi.tar.gz"
        download_file(CLEAN_MIDI_URL, tar_path, "Lakh clean MIDI")
        extract_tar(tar_path, data_dir / "clean_midi")

        print("\nStep 2: Skipping genre labels (using content-based assignment)")
        genre_labels = {}  # Will assign by MIDI content analysis
        midi_files = list((data_dir / "clean_midi").rglob("*.mid"))
        print(f"  Found {len(midi_files)} MIDI files")

    # ── Step 2: Assign genres ─────────────────────────────────────────────────
    print("\nStep 3: Assigning genres...")
    genre_files: Dict[str, List[Path]] = defaultdict(list)

    for mf in midi_files:
        if midi_dir:
            # For custom dirs: assign genre from parent folder name
            parent = mf.parent.name.lower()
            for g in genres:
                if g in parent or any(kw in parent for kw in GENRE_KEYWORDS.get(g, [])):
                    genre_files[g].append(mf)
                    break
            else:
                # Assign to first genre as default
                genre_files[genres[0]].append(mf)
        else:
            genre = assign_genre(mf.name, genre_labels)
            if genre and genre in genres:
                genre_files[genre].append(mf)

    for g, files in genre_files.items():
        print(f"  {g}: {len(files)} files")

    # ── Step 3: Parse chords ──────────────────────────────────────────────────
    print("\nStep 4: Parsing chord progressions...")
    learned = {}

    for genre in genres:
        files = genre_files.get(genre, [])
        if not files:
            print(f"  {genre}: no files found, skipping")
            continue

        # Sample if too many
        if len(files) > max_files_per_genre:
            files = random.sample(files, max_files_per_genre)

        print(f"  Parsing {len(files)} {genre} files...")
        sequences = []
        ok = 0
        for i, mf in enumerate(files):
            if i % 50 == 0:
                print(f"    {i}/{len(files)}...", end="\r")
            chords = parse_midi_to_chords(mf)
            if len(chords) >= 4:
                sequences.append(chords)
                ok += 1

        print(f"  {genre}: {ok}/{len(files)} files yielded chords")

        if sequences:
            matrix = build_transition_matrix(sequences)
            learned[genre] = {
                "file_count": ok,
                "unique_chords": len(matrix["first_order"]),
                "transitions": matrix,
            }
            print(f"    → {len(matrix['first_order'])} unique chords, "
                  f"{sum(len(v) for v in matrix['first_order'].values())} transitions")

    # ── Step 4: Save ──────────────────────────────────────────────────────────
    output_path = Path("music_engine/learned_transitions.json")
    with open(output_path, "w") as f:
        json.dump(learned, f, indent=2)
    print(f"\n✓ Saved learned transitions → {output_path}")

    # Print summary
    print("\n=== Summary ===")
    for genre, data in learned.items():
        fo = data["transitions"]["first_order"]
        so = data["transitions"]["second_order"]
        print(f"  {genre}: {data['file_count']} songs, "
              f"{data['unique_chords']} chords, "
              f"{len(so)} bigrams")

    print("""
Next step: update music_engine/theory.py to use learned transitions.
Run: python -m music_engine.apply_learned_transitions
""")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Parse MIDI corpus for Pyxel Oracle")
    parser.add_argument("--genres", nargs="+",
                        default=["rock", "jazz", "classical"],
                        choices=list(GENRE_KEYWORDS.keys()),
                        help="Genres to parse")
    parser.add_argument("--midi_dir", type=Path, default=None,
                        help="Use your own MIDI directory instead of downloading Lakh")
    parser.add_argument("--data_dir", type=Path,
                        default=Path("data/midi_corpus"),
                        help="Where to store downloaded data")
    parser.add_argument("--max_files", type=int, default=500,
                        help="Max files per genre (default 500)")
    args = parser.parse_args()

    main(args.genres, args.midi_dir, args.data_dir, args.max_files)
