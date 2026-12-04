"""
music_engine/download_freemidi.py
===================================
Downloads MIDI files from FreeMidi.org using the pre-parsed metadata
from github.com/josephding23/Free-Midi-Library (20k+ files with
genre, key, meter, tempo already extracted).

This extends the Lakh corpus with genre-tagged songs including
compound time signatures (5/4, 7/4, 12/8 etc.)

Usage:
  python -m music_engine.download_freemidi --genres rock eurobeat funk --max 200
  python -m music_engine.download_freemidi --meters 7/4 5/4 --max 100
"""

import argparse
import json
import time
import urllib.request
from pathlib import Path
from typing import List, Optional

# FreeMidi metadata JSON (pre-parsed by smpol/FreeMIDI-Downloader)
METADATA_URL = "https://raw.githubusercontent.com/smpol/FreeMIDI-Downloader/main/midi_files.json"
DOWNLOAD_BASE = "https://freemidi.org/getter-"

GENRE_MAP = {
    "rock":     ["rock","hard rock","punk","alternative","metal"],
    "eurobeat": ["eurobeat","eurodance","dance","italo","j-pop","anime"],
    "funk":     ["funk","soul","r&b","groove"],
    "jazz":     ["jazz","blues","swing","bebop"],
    "classical":["classical","orchestral"],
    "country":  ["country","folk","bluegrass"],
    "rap":      ["rap","hip hop","hip-hop","trap"],
}

COMPOUND_METERS = {"5/4","7/4","6/8","12/8","3/4","9/8"}

def main(genres: List[str], meters: List[str], max_per_genre: int, data_dir: Path):
    data_dir.mkdir(parents=True, exist_ok=True)
    
    # Download metadata
    meta_path = data_dir / "freemidi_metadata.json"
    if not meta_path.exists():
        print("Downloading FreeMidi metadata...")
        urllib.request.urlretrieve(METADATA_URL, meta_path)
        print(f"✓ Metadata downloaded")
    
    with open(meta_path) as f:
        metadata = json.load(f)
    
    print(f"Total files in metadata: {len(metadata)}")
    
    # Filter by genre and/or meter
    genre_buckets = {g: [] for g in genres}
    meter_bucket = []
    
    for item in metadata:
        item_genre = item.get("genre", [""])[0].lower() if item.get("genre") else ""
        item_meter = item.get("meter", "4/4")
        item_id = item.get("file", "").replace(".mid","")
        
        # Compound meter filter
        if meters and item_meter in meters:
            meter_bucket.append(item)
        
        # Genre filter
        for g in genres:
            keywords = GENRE_MAP.get(g, [g])
            if any(kw in item_genre for kw in keywords):
                genre_buckets[g].append(item)
                break
    
    print(f"Compound meter files: {len(meter_bucket)}")
    for g, files in genre_buckets.items():
        print(f"  {g}: {len(files)} files")
    
    # Download
    downloaded = 0
    failed = 0
    
    def download_item(item, dest_dir: Path):
        nonlocal downloaded, failed
        item_id = item.get("file", "").replace(".mid","").replace(".midi","")
        if not item_id:
            return
        dest = dest_dir / f"{item_id}.mid"
        if dest.exists():
            return
        url = DOWNLOAD_BASE + item_id
        try:
            urllib.request.urlretrieve(url, dest)
            time.sleep(0.3)  # be polite
            downloaded += 1
        except Exception as e:
            failed += 1
    
    # Download genre files
    for g, files in genre_buckets.items():
        if not files:
            continue
        import random; random.shuffle(files)
        dest_dir = data_dir / g
        dest_dir.mkdir(exist_ok=True)
        count = 0
        for item in files:
            if count >= max_per_genre:
                break
            download_item(item, dest_dir)
            count += 1
        print(f"  {g}: downloaded to {dest_dir}")
    
    # Download compound meter files
    if meter_bucket:
        import random; random.shuffle(meter_bucket)
        dest_dir = data_dir / "compound_meters"
        dest_dir.mkdir(exist_ok=True)
        for item in meter_bucket[:max_per_genre]:
            download_item(item, dest_dir)
        print(f"  compound meters: downloaded to {dest_dir}")
    
    print(f"\n✓ Done: {downloaded} downloaded, {failed} failed")
    print(f"\nNow parse with:")
    print(f"  python -m music_engine.corpus_parser --midi_dir {data_dir} --genres {' '.join(genres)}")

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--genres", nargs="+", default=["rock","funk","eurobeat"])
    p.add_argument("--meters", nargs="+", default=[])
    p.add_argument("--max", type=int, default=200)
    p.add_argument("--data_dir", type=Path, default=Path("data/freemidi"))
    args = p.parse_args()
    main(args.genres, args.meters, args.max, args.data_dir)
