"""
music_engine/apply_learned_transitions.py  (v2)
================================================
Wires learned_transitions.json into the chord generation pipeline as a
second-order Markov chain with quality filtering and minimum-count pruning.

CHANGES FROM v1
---------------
- Quality filter: sus4/sus2 are stripped from progressions (voice-leading
  embellishments, not structural chords)
- Minimum-count threshold: transitions seen < MIN_COUNT times are discarded
  (removes MIDI parsing noise from low-quality files)
- Genre fallback chain: anime/country/funk/rap use a related genre's corpus
  if their own isn't present
- Clean --verify output with quality assessment

VERIFICATION
------------
    python -m music_engine.apply_learned_transitions --verify
"""

import json
import random
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# ─────────────────────────────────────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────────────────────────────────────

_CORPUS_PATH = Path(__file__).parent / "learned_transitions.json"

# Discard transitions seen fewer than this many times in the corpus.
MIN_COUNT = 2

# Chord qualities that should never be structural progression chords.
BANNED_QUALITIES = {"sus2", "sus4", "aug"}

# Qualities only allowed in specific genres (not listed = allowed everywhere)
GENRE_QUALITY_ALLOW = {
    "dim":    {"jazz", "classical", "anime"},
    "dim7":   {"jazz", "classical"},
    "maj7":   {"jazz", "anime", "classical", "funk", "country", "eurobeat"},
    "min7":   {"jazz", "anime", "classical", "funk", "country", "eurobeat"},
    "min7b5": {"jazz"},
}

# If genre not in corpus, borrow transitions from this genre instead
GENRE_FALLBACK = {
    "anime":   "jazz",
    "country": "classical",
    "funk":    "jazz",
    "rap":     "rock",
}

# ─────────────────────────────────────────────────────────────────────────────
# CORPUS LOADING
# ─────────────────────────────────────────────────────────────────────────────

_corpus: Optional[Dict] = None
_filtered_cache: Dict[str, Tuple[Dict, Dict]] = {}


def _load_corpus() -> Dict:
    global _corpus
    if _corpus is None:
        if _CORPUS_PATH.exists():
            try:
                _corpus = json.loads(_CORPUS_PATH.read_text(encoding="utf-8"))
            except Exception as e:
                print(f"[LearnedTransitions] Failed to load: {e}")
                _corpus = {}
        else:
            _corpus = {}
    return _corpus


def _quality_ok(chord: str, genre: str) -> bool:
    parts = chord.strip().split(" ", 1)
    if len(parts) < 2:
        return True
    quality = parts[1]
    if quality in BANNED_QUALITIES:
        return False
    if quality in GENRE_QUALITY_ALLOW:
        return genre in GENRE_QUALITY_ALLOW[quality]
    return True


def _filter_tables(fo_raw: Dict, so_raw: Dict, genre: str) -> Tuple[Dict, Dict]:
    fo: Dict = {}
    for src, targets in fo_raw.items():
        if not _quality_ok(src, genre):
            continue
        good = {t: c for t, c in targets.items()
                if c >= MIN_COUNT and _quality_ok(t, genre)}
        if good:
            fo[src] = good

    so: Dict = {}
    for key, targets in so_raw.items():
        parts = key.split("|", 1)
        if len(parts) != 2:
            continue
        c1, c2 = parts
        if not _quality_ok(c1, genre) or not _quality_ok(c2, genre):
            continue
        good = {t: c for t, c in targets.items()
                if c >= MIN_COUNT and _quality_ok(t, genre)}
        if good:
            so[key] = good

    return fo, so


def _get_tables(genre: str) -> Tuple[Dict, Dict]:
    if genre in _filtered_cache:
        return _filtered_cache[genre]

    corpus = _load_corpus()
    resolved = genre
    if genre not in corpus:
        resolved = GENRE_FALLBACK.get(genre, "rock")
        if resolved not in corpus:
            resolved = next(iter(corpus), None)

    if not resolved or resolved not in corpus:
        return {}, {}

    t = corpus[resolved]["transitions"]
    fo, so = _filter_tables(t.get("first_order", {}), t.get("second_order", {}), genre)
    _filtered_cache[genre] = (fo, so)
    return fo, so


# ─────────────────────────────────────────────────────────────────────────────
# DIATONIC POOL
# ─────────────────────────────────────────────────────────────────────────────

_NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
_ENHARMONIC = {"Db": "C#", "Eb": "D#", "Gb": "F#", "Ab": "G#", "Bb": "A#"}

_MAJOR_DEGREES = [(0,"maj"),(2,"min"),(4,"min"),(5,"maj"),(7,"maj"),(9,"min"),(11,"dim")]
_MINOR_DEGREES = [(0,"min"),(2,"dim"),(3,"maj"),(5,"min"),(7,"min"),(8,"maj"),(10,"maj")]

# Quality upgrades per genre: semitones_from_root → extended quality
_EXTENSIONS: Dict[str, Dict[int, str]] = {
    "jazz": {0:"maj7", 2:"min7", 4:"min7", 5:"maj7", 7:"dom7", 9:"min7"},
    "anime": {0:"min7", 3:"maj7", 5:"min7", 7:"min7", 8:"maj7"},
    "funk": {0:"dom7", 5:"dom7", 7:"dom7", 10:"dom7"},
    "classical": {7:"dom7"},
}
_NO_EXTENSIONS = {"rock", "country", "rap", "eurobeat"}

# Extra chromatic chords beyond the diatonic 7 (secondary dominants etc.)
_EXTRAS: Dict[str, List[Tuple[int, str]]] = {
    "jazz":      [(7,"dom7"), (2,"dom7"), (9,"dom7")],
    "anime":     [(7,"maj")],
    "classical": [(7,"dom7"), (2,"dom7")],
}


def _diatonic_pool(root_name: str, mode: str, genre: str) -> List[str]:
    root_name = _ENHARMONIC.get(root_name, root_name)
    if root_name not in _NOTES:
        root_name = "C"
    root_idx = _NOTES.index(root_name)

    degrees = _MAJOR_DEGREES if mode == "major" else _MINOR_DEGREES
    ext_map = {} if genre in _NO_EXTENSIONS else _EXTENSIONS.get(genre, {})

    pool = []
    for semitones, base_q in degrees:
        note = _NOTES[(root_idx + semitones) % 12]
        quality = ext_map.get(semitones, base_q)
        chord = f"{note} {quality}"
        if _quality_ok(chord, genre):
            pool.append(chord)

    for semitones, quality in _EXTRAS.get(genre, []):
        note = _NOTES[(root_idx + semitones) % 12]
        chord = f"{note} {quality}"
        if chord not in pool and _quality_ok(chord, genre):
            pool.append(chord)

    return pool


# ─────────────────────────────────────────────────────────────────────────────
# MARKOV SAMPLER
# ─────────────────────────────────────────────────────────────────────────────

def _root_of(chord: str) -> str:
    return chord.split()[0] if " " in chord else chord


def _match_to_pool(
    dist: Dict[str, int],
    pool: List[str],
    temperature: float,
) -> List[Tuple[str, float]]:
    """
    Map corpus chord names to allowed pool members by root matching.
    Exact match > root match. Returns (pool_chord, weight) list.
    """
    root_to_pool: Dict[str, str] = {}
    for ac in pool:
        r = _root_of(ac)
        if r not in root_to_pool:
            root_to_pool[r] = ac

    result: Dict[str, float] = {}
    for chord, count in dist.items():
        if count < MIN_COUNT:
            continue
        if chord in pool:
            w = float(count) ** (1.0 / max(temperature, 0.1))
            result[chord] = result.get(chord, 0.0) + w
        else:
            r = _root_of(chord)
            if r in root_to_pool:
                pc = root_to_pool[r]
                w = float(count) ** (1.0 / max(temperature, 0.1))
                result[pc] = result.get(pc, 0.0) + w

    return list(result.items())


def sample_next_chord(
    prev1: str,
    genre: str,
    allowed_pool: List[str],
    prev2: Optional[str] = None,
    temperature: float = 1.0,
) -> str:
    """
    Sample next chord: second-order → first-order → diatonic random.
    Never returns prev1 unless it's the only option.
    """
    fo, so = _get_tables(genre)

    # Second-order
    if prev2 is not None:
        so_dist = so.get(f"{prev2}|{prev1}", {})
        if so_dist:
            candidates = _match_to_pool(so_dist, allowed_pool, temperature)
            non_repeat = [(c, w) for c, w in candidates if c != prev1]
            candidates = non_repeat or candidates
            if candidates:
                chords, weights = zip(*candidates)
                return random.choices(list(chords), weights=list(weights), k=1)[0]

    # First-order
    fo_dist = fo.get(prev1, {})
    if fo_dist:
        candidates = _match_to_pool(fo_dist, allowed_pool, temperature)
        non_repeat = [(c, w) for c, w in candidates if c != prev1]
        candidates = non_repeat or candidates
        if candidates:
            chords, weights = zip(*candidates)
            return random.choices(list(chords), weights=list(weights), k=1)[0]

    # Diatonic fallback
    choices = [c for c in allowed_pool if c != prev1] or allowed_pool
    return random.choice(choices)


# ─────────────────────────────────────────────────────────────────────────────
# START CHORD
# ─────────────────────────────────────────────────────────────────────────────

_START_OPTS: Dict[Tuple[str, str], List[Tuple[int, str]]] = {
    ("eurobeat", "major"):  [(0,"min"), (0,"min")],
    ("eurobeat", "minor"):  [(0,"min")],
    ("rock",     "minor"):  [(0,"min"), (0,"min"), (5,"min")],
    ("rock",     "major"):  [(0,"maj"), (7,"maj")],
    ("jazz",     "major"):  [(2,"min7"), (0,"maj7"), (5,"maj7")],
    ("jazz",     "minor"):  [(0,"min7"), (5,"min7")],
    ("anime",    "minor"):  [(0,"min"), (0,"min7"), (8,"maj")],
    ("anime",    "major"):  [(0,"maj"), (9,"min")],
    ("country",  "major"):  [(0,"maj"), (0,"maj"), (7,"maj")],
    ("classical","major"):  [(0,"maj"), (5,"maj"), (2,"min")],
    ("classical","minor"):  [(0,"min"), (8,"maj")],
    ("funk",     "major"):  [(0,"dom7"), (0,"dom7")],
    ("rap",      "minor"):  [(0,"min"), (0,"min")],
}


def _pick_start(root_name: str, mode: str, genre: str, pool: List[str]) -> str:
    root_name = _ENHARMONIC.get(root_name, root_name)
    if root_name not in _NOTES:
        root_name = "C"
    root_idx = _NOTES.index(root_name)

    opts = list(_START_OPTS.get((genre, mode), [(0, "min" if mode == "minor" else "maj")]))
    random.shuffle(opts)
    for semitones, quality in opts:
        note = _NOTES[(root_idx + semitones) % 12]
        candidate = f"{note} {quality}"
        if candidate in pool:
            return candidate
        # Degrade quality (e.g. min7 → min) if exact not in pool
        base_q = quality.rstrip("7").rstrip("maj").rstrip("min") or quality
        base_q = "maj" if "maj" in quality else ("min" if "min" in quality else quality)
        base_candidate = f"{note} {base_q}"
        if base_candidate in pool:
            return base_candidate

    return pool[0] if pool else f"{root_name} {'min' if mode == 'minor' else 'maj'}"


# ─────────────────────────────────────────────────────────────────────────────
# PUBLIC: learned_locked_prog()
# ─────────────────────────────────────────────────────────────────────────────

def learned_locked_prog(
    root_name: str,
    mode: str,
    length: int,
    genre: str,
    temperature: float = 1.0,
) -> List[str]:
    """
    Drop-in replacement for locked_prog() in midi_builder.py.

    Uses second-order Markov, constrained to diatonic pool for (root, mode).
    Falls back to locked_prog() if corpus tables are empty.
    """
    pool = _diatonic_pool(root_name, mode, genre)
    fo, _ = _get_tables(genre)

    if not pool or not fo:
        try:
            from .midi_builder import locked_prog as _lp
            return _lp(root_name, mode, length, genre)
        except Exception:
            # If even that fails, return basic diatonic random
            if not pool:
                pool = [f"{root_name} {'min' if mode=='minor' else 'maj'}"]
            return [random.choice(pool) for _ in range(length)]

    start = _pick_start(root_name, mode, genre, pool)
    prog = [start]
    prev2: Optional[str] = None
    prev1 = start

    for _ in range(length - 1):
        nxt = sample_next_chord(prev1, genre, pool, prev2, temperature)
        prog.append(nxt)
        prev2 = prev1
        prev1 = nxt

    return prog


# ─────────────────────────────────────────────────────────────────────────────
# STATS (for /api/music/corpus endpoint)
# ─────────────────────────────────────────────────────────────────────────────

def get_corpus_stats() -> Dict:
    corpus = _load_corpus()
    if not corpus:
        return {"status": "empty", "message": "Run corpus_parser.py first"}
    stats: Dict = {"status": "loaded", "genres": {}}
    for genre, data in corpus.items():
        fo_raw = data["transitions"]["first_order"]
        so_raw = data["transitions"]["second_order"]
        fo, so = _get_tables(genre)
        stats["genres"][genre] = {
            "file_count":             data.get("file_count", "?"),
            "unique_chords_raw":      len(fo_raw),
            "unique_chords_filtered": len(fo),
            "transitions_raw":        sum(sum(v.values()) for v in fo_raw.values()),
            "transitions_filtered":   sum(sum(v.values()) for v in fo.values()),
            "bigrams_filtered":       len(so),
            "top_chords":             sorted(fo, key=lambda c: sum(fo[c].values()), reverse=True)[:5],
        }
    return stats


# ─────────────────────────────────────────────────────────────────────────────
# VERIFY / CLI
# ─────────────────────────────────────────────────────────────────────────────

def _verify():
    print("\n=== Pyxel Oracle — Learned Transitions v2 ===\n")
    corpus = _load_corpus()
    if not corpus:
        print("No corpus found. Run:")
        print("  python -m music_engine.corpus_parser --genres rock jazz classical eurobeat")
        return

    stats = get_corpus_stats()
    print(f"  {'genre':<12} {'songs':>5}  {'chords':>12}  {'transitions':>18}  {'bigrams':>8}")
    print(f"  {'-'*12} {'-'*5}  {'-'*12}  {'-'*18}  {'-'*8}")
    for genre, gs in stats["genres"].items():
        cr = gs["unique_chords_raw"]; cf = gs["unique_chords_filtered"]
        tr = gs["transitions_raw"];  tf = gs["transitions_filtered"]
        print(f"  {genre:<12} {gs['file_count']:>5}  "
              f"  {cr:>4}→{cf:<4}      {tr:>7}→{tf:<7}    {gs['bigrams_filtered']:>6}")
        print(f"  {'':12}        top: {', '.join(gs['top_chords'])}")

    print("\nSample progressions (8 chords):")
    print(f"  {'genre':<12} {'key':<9}  progression")
    print(f"  {'-'*12} {'-'*9}  {'-'*56}")
    test_cases = [
        ("C", "minor", "rock"),
        ("A", "minor", "anime"),
        ("F", "major", "jazz"),
        ("C", "minor", "eurobeat"),
        ("G", "major", "country"),
        ("C", "major", "classical"),
        ("C", "major", "funk"),
    ]
    all_ok = True
    for root, mode, genre in test_cases:
        prog = learned_locked_prog(root, mode, 8, genre)
        sus_leak = [c for c in prog if "sus" in c]
        repeats = sum(1 for i in range(1, len(prog)) if prog[i] == prog[i-1])
        issues = []
        if sus_leak:
            issues.append(f"⚠ sus: {sus_leak}")
            all_ok = False
        if repeats > 2:
            issues.append(f"⚠ {repeats} repeats")
            all_ok = False
        flag = "  " + " ".join(issues) if issues else ""
        print(f"  {genre:<12} {root} {mode:<6}  {' | '.join(prog)}{flag}")

    print()
    if all_ok:
        print("✓ All clean — no sus leakage, acceptable variety.\n")
    else:
        print("⚠ Issues found — check MIN_COUNT or BANNED_QUALITIES settings.\n")

    print("Next steps:")
    print("  python midi_builder_patch.py   (patch midi_builder.py)")
    print("  Restart uvicorn, generate music from the Music tab\n")


if __name__ == "__main__":
    _verify()
