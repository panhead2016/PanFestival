#!/usr/bin/env python3
"""
fest2ch.py

This tool allows you to export Fortnite Festival songs into Clone Hero / YARG / your favourite 5-fret rhythm game.
"""

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

import requests
import mido
from tqdm import tqdm

# When bundled into a windowed EXE, keep child tools (blurlconvert, ffmpeg)
# from flashing console windows.
CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

# URLs

SPARK_TRACKS_URL = (
    "https://fortnitecontent-website-prod07.ol.epicgames.com/"
    "content/api/pages/fortnite-game/spark-tracks"
)

ARCHIVE_README_RAW = (
    "https://raw.githubusercontent.com/BeastFNCreative/"
    "fortnite-blurl-archive/refs/heads/main/spark-tracks/README.md"
)

AKAMAI_MASTER_BLURL_FMT = "https://fortnite-vod.akamaized.net/{vuid}/master.blurl"

EXCLUDE_KEYWORDS = ("instrumental", "preview", "stereo", "(v2)")

# AES Key for Festival MIDI Decryption
FNF_AES_KEY = bytes.fromhex("29B4AC18D090166559244E15548BD4C11B98D33AD57F7B0D9BFFF6CEB7CF6145")

# General helpers

def sanitize_folder_name(name: str, max_len: int = 140) -> str:
    name = (name or "").strip()
    name = re.sub(r"[<>:\"/\\|?*\x00-\x1F]", "_", name)
    name = re.sub(r"\s+", " ", name).strip()
    return (name[:max_len].rstrip(" .") or "Unknown Song")


def download_file(url: str, out_path: Path, timeout: int = 60,
                  progress_tag: Optional[str] = None) -> None:
    """
    Downloads to a .part file first, then renames on success.
    This prevents corrupt/partial files from tricking the script later.
    With progress_tag set, prints [[PF_DL]] <tag> <frac> lines as bytes
    arrive (used by the GUI for the master.blurl download, the long one).
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = out_path.with_suffix(out_path.suffix + ".part")

    try:
        with requests.get(url, stream=True, timeout=timeout) as r:
            r.raise_for_status()
            total = int(r.headers.get("Content-Length") or 0)
            got = 0
            last_frac = -1.0
            with open(temp_path, "wb") as f:
                for chunk in r.iter_content(1024 * 256):
                    if chunk:
                        f.write(chunk)
                        got += len(chunk)
                        if progress_tag and total:
                            frac = got / total
                            if frac - last_frac >= 0.02 or frac >= 1.0:
                                last_frac = frac
                                print(f"[[PF_DL]] {progress_tag} {frac:.3f}", flush=True)
        # this should be reanmed ONLY if the download and write were successful
        temp_path.rename(out_path)
    except Exception:
        # if it failed for whatever reason, just clean it up
        if temp_path.exists():
            temp_path.unlink()
        raise


def download_text(url: str, timeout: int = 60) -> str:
    r = requests.get(url, timeout=timeout)
    r.raise_for_status()
    return r.text


def iter_track_entries(data: Dict[str, Any]) -> Iterable[Tuple[str, Dict[str, Any]]]:
    for key, val in data.items():
        if isinstance(val, dict) and isinstance(val.get("track"), dict):
            yield key, val["track"]


def first_str(track_info: Dict[str, Any], keys: Iterable[str]) -> Optional[str]:
    for k in keys:
        v = track_info.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def norm_title_for_match(s: str) -> str:
    s = (s or "").lower().strip()
    s = s.replace(" and ", " & ")
    s = s.replace("feat.", "ft.").replace("featuring", "ft").replace("feat", "ft")
    s = s.replace("—", "-").replace("–", "-")
    s = re.sub(r"[^a-z0-9\s\-\.&,]", "", s)  # keep commas/& for artist lists
    s = re.sub(r"\s+", " ", s).strip()
    return s


def require_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("ffmpeg was not found in PATH. Please install ffmpeg and try again.")


def build_vuid_maps() -> Tuple[Dict[str, str], Dict[str, str], Dict[str, str]]:
    readme = download_text(ARCHIVE_README_RAW)

    full_lookup: Dict[str, str] = {}
    vuid_to_desc: Dict[str, str] = {}

    for line in readme.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        if "VUID" in line or "---" in line:
            continue

        parts = [p.strip() for p in line.strip("|").split("|")]
        if len(parts) < 2:
            continue

        vuid_cell, desc = parts[0], parts[1]
        if any(k in desc.lower() for k in EXCLUDE_KEYWORDS):
            continue

        m = re.search(r"\[([A-Za-z0-9]+)\]", vuid_cell)
        vuid = m.group(1) if m else vuid_cell

        key = norm_title_for_match(desc)
        full_lookup.setdefault(key, vuid)
        vuid_to_desc.setdefault(vuid, desc)

    # title-only index (unique only)
    title_to_vuid: Dict[str, str] = {}
    collisions = set()

    for full_key, vuid in full_lookup.items():
        if " - " in full_key:
            title_key = full_key.split(" - ", 1)[1].strip()
        else:
            title_key = full_key.strip()

        if title_key in title_to_vuid and title_to_vuid[title_key] != vuid:
            collisions.add(title_key)
        else:
            title_to_vuid[title_key] = vuid

    for t in collisions:
        title_to_vuid.pop(t, None)

    return full_lookup, title_to_vuid, vuid_to_desc

# MIDI processing: deletes the pad vocals/drums/guitar/bass tracks, and renames the pro tracks to part tracks for use in CH/YARG.
# Feel free to remove this if you're wanting to use these tracks in Encore, for instance. Shoutout Encore btw, y'all are cool.

DELETE_TRACKS = {"PART VOCALS", "PART DRUMS", "PART GUITAR", "PART BASS"}
RENAME_TRACKS = {
    "PRO VOCALS": "PART VOCALS",
    "PLASTIC DRUMS": "PART DRUMS",
    "PLASTIC BASS": "PART BASS",
    "PLASTIC GUITAR": "PART GUITAR",
    "PLASTIC KEYS": "PART KEYS",
}

# Pad mode (--pad): the PART tracks ARE the pad (gamepad) charts. Keep them
# exactly as they are and drop the pro/plastic instrument tracks instead, so
# the exported song plays the pad chart in any game that reads PART tracks
# (e.g. Stage Tour customs).
PAD_DELETE_TRACKS = {"PRO VOCALS", "PLASTIC DRUMS", "PLASTIC BASS", "PLASTIC GUITAR", "PLASTIC KEYS"}

# Pad-guitar mode (--pad-guitar): nothing is deleted. The pad guitar keeps the
# PART GUITAR slot (the chart Stage Tour plays), the plastic guitar stays in
# the file under its original PLASTIC GUITAR name, the other pad tracks are
# preserved as PAD *, and every other pro/plastic track converts as normal.
PAD_GUITAR_RENAME_TRACKS = {
    "PRO VOCALS": "PART VOCALS",
    "PLASTIC DRUMS": "PART DRUMS",
    "PLASTIC BASS": "PART BASS",
    "PLASTIC KEYS": "PART KEYS",
    "PART DRUMS": "PAD DRUMS",
    "PART BASS": "PAD BASS",
    "PART VOCALS": "PAD VOCALS",
}

# STSuite mode (--stsuite): the layout STSuite's own parser is written for
# (verified in game 2026-12-30 with a hand-built Switch Up file). The pad
# guitar chart goes under its dedicated PAD GUITAR name (STSuite reads its
# lifts and power phrases from it and builds the real 4/5-lane pad tracks);
# the plastic charts take the regular PART slots; the other pad charts and
# the keys tracks are dropped (Stage Tour has no part for them). Vocals keep
# the stock behaviour (PRO VOCALS wins the PART VOCALS slot when present).
STSUITE_DELETE_TRACKS = {"PART VOCALS", "PART DRUMS", "PART BASS", "PLASTIC KEYS", "PART KEYS"}
STSUITE_RENAME_TRACKS = {
    "PRO VOCALS": "PART VOCALS",
    "PLASTIC DRUMS": "PART DRUMS",
    "PLASTIC BASS": "PART BASS",
    "PLASTIC GUITAR": "PART GUITAR",
    "PART GUITAR": "PAD GUITAR",
}

def ini_has_charter(path: Path, charter: str) -> bool:
    """True if the song.ini at path already carries the given charter."""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return False
    return any(line.strip() == f"charter = {charter}" for line in text.splitlines())

def midi_has_pad_guitar(path: Path) -> bool:
    """True if the MIDI at path already contains a PAD GUITAR track."""
    try:
        mid = mido.MidiFile(path)
    except Exception:
        return False
    return any(get_track_name(t) == "PAD GUITAR" for t in mid.tracks)

STSUITE_CHARTER = "Epic Games"
DONE_MARKER = "panfestival.done"

# Set to True by a host GUI to stop the run cleanly between songs.
CANCEL_REQUESTED = False
# Tap entries (the pad charts): one entry per part, built with the
# STSuite layout — the part's pad chart in the PAD GUITAR slot, plastic
# charts in the PART slots. Each part gets its own library root named
# "<base> - Tap <Part>" beside the main library folder.
TAP_PARTS = (
    ("PART GUITAR", "Guitar"),
    ("PART BASS", "Bass"),
    ("PART DRUMS", "Drums"),
    ("PART VOCALS", "Vocals"),
)
# Pro entries (the plastic charts): the raw track each part comes from.
PRO_RAW_TRACKS = {"guitar": "PLASTIC GUITAR", "bass": "PLASTIC BASS",
                  "drums": "PLASTIC DRUMS", "vocals": "PRO VOCALS"}
STEM_FILES = ("drums.ogg", "bass.ogg", "guitar.ogg", "vocals.ogg", "song.ogg")

def copy_stems_into(main_dir: Path, folders) -> None:
    """Copy any converted audio stems from the main song folder into the
    given extra-entry folders (only files they are missing)."""
    for folder in folders:
        for stem in STEM_FILES:
            src = main_dir / stem
            dst = folder / stem
            if src.exists() and not dst.exists():
                shutil.copy2(src, dst)

def write_stsuite_extras(mid_path, main_dir: Path, entries,
                         display: str, title: str, artist: str, year: str,
                         diffs) -> list:
    """Write Tap entries for one song. `entries` is a list of
    (pad_source_track, folder) pairs — one per selected Tap part. Each
    entry is a complete song folder: the full STSuite layout (plastic
    charts included) with the named pad chart in the PAD GUITAR slot.
    Returns the entry folders (for stem copying)."""
    present = {}
    if mid_path is not None:
        src_mid = mido.MidiFile(mid_path)
        for t in src_mid.tracks:
            n = sum(1 for m in t if m.type == "note_on" and m.velocity > 0)
            if n:
                present[get_track_name(t)] = n
    folders = []
    for src_name, folder in entries:
        if mid_path is not None and src_name not in present:
            continue
        if mid_path is None and not folder.exists():
            continue
        folders.append(folder)
        folder.mkdir(parents=True, exist_ok=True)
        # The ini always carries the plain title and the Epic Games
        # charter, even on folders an earlier run already completed.
        write_song_ini(folder, title=title or "", artist=artist or "", year=year, diffs=diffs, charter=STSUITE_CHARTER)
        if is_song_complete(folder) or mid_path is None:
            continue
        fix_midi(mid_path, folder / "notes.mid", stsuite=True, pad_source=src_name)
        art = main_dir / "album.jpg"
        if art.exists() and not (folder / "album.jpg").exists():
            shutil.copy2(art, folder / "album.jpg")
        copy_stems_into(main_dir, [folder])
    return folders

def get_track_name(track: mido.MidiTrack) -> str:
    for msg in track:
        if msg.type == "track_name":
            return (msg.name or "").strip()
    return ""

def set_track_name(track: mido.MidiTrack, name: str) -> None:
    for msg in track:
        if msg.type == "track_name":
            msg.name = name
            return
    track.insert(0, mido.MetaMessage("track_name", name=name, time=0))

def fix_midi(in_mid: Path, out_mid: Path, pad: bool = False, pad_guitar: bool = False, stsuite: bool = False, pad_source: str = "PART GUITAR", pro: bool = False, pro_parts=None) -> None:
    if pro:
        # Pro entry: plastic charts only, in the PART slots; every pad
        # track is dropped, and so is any plastic part the user did not
        # select. No PAD GUITAR track is written.
        delete_tracks = {"PART GUITAR", "PART BASS", "PART DRUMS", "PART VOCALS",
                         "PLASTIC KEYS", "PART KEYS"}
        if pro_parts is not None:
            for part, raw in PRO_RAW_TRACKS.items():
                if part not in pro_parts:
                    delete_tracks.add(raw)
        rename_tracks = {k: v for k, v in STSUITE_RENAME_TRACKS.items() if k != "PART GUITAR"}
    elif stsuite:
        delete_tracks = STSUITE_DELETE_TRACKS
        rename_tracks = STSUITE_RENAME_TRACKS
    elif pad_guitar:
        delete_tracks = set()
        rename_tracks = PAD_GUITAR_RENAME_TRACKS
    elif pad:
        delete_tracks = PAD_DELETE_TRACKS
        rename_tracks = {}
    else:
        delete_tracks = DELETE_TRACKS
        rename_tracks = RENAME_TRACKS

    mid = mido.MidiFile(in_mid)
    vocals_pad_copy = None
    if stsuite:
        # PART VOCALS is only dropped when PRO VOCALS exists to take the
        # slot; songs whose only vocals track is PART VOCALS keep it.
        present = {get_track_name(t) for t in mid.tracks}
        if "PRO VOCALS" not in present:
            delete_tracks = delete_tracks - {"PART VOCALS"}
        if pad_source != "PART GUITAR":
            # An extra entry: a different pad chart takes the PAD GUITAR
            # slot; the pad guitar track itself is dropped.
            rename_tracks = {k: v for k, v in rename_tracks.items() if k != "PART GUITAR"}
            delete_tracks = delete_tracks | {"PART GUITAR"}
            if pad_source == "PART VOCALS":
                # PART VOCALS keeps its normal slot handling AND is copied
                # into the pad slot below (the pad rendition of the melody).
                pass
            else:
                delete_tracks = delete_tracks - {pad_source}
                rename_tracks[pad_source] = "PAD GUITAR"
    new_mid = mido.MidiFile(type=mid.type, ticks_per_beat=mid.ticks_per_beat)

    pad_guitar_out = None
    for t in mid.tracks:
        name = get_track_name(t)
        if stsuite and pad_source == "PART VOCALS" and name == "PART VOCALS" and vocals_pad_copy is None:
            vocals_pad_copy = mido.MidiTrack(msg.copy() for msg in t)
        if name in delete_tracks:
            continue

        nt = mido.MidiTrack(t)
        if name in rename_tracks:
            set_track_name(nt, rename_tracks[name])

        new_mid.tracks.append(nt)
        # In the pad modes the input PART GUITAR track IS the pad guitar
        # chart and keeps the PART GUITAR name on output; remember it so a
        # PAD GUITAR duplicate can be appended below.
        if (pad or pad_guitar) and not stsuite and name == "PART GUITAR" and pad_guitar_out is None:
            pad_guitar_out = nt

    # Pad modes only: also emit the pad guitar chart under the dedicated
    # PAD GUITAR name, as an exact duplicate of the PART GUITAR track above.
    # Tools that read PART tracks (Clone Hero, Stage Tour's current mod)
    # see no change at all; STSuite reads PAD GUITAR as
    # its collision-free pad source.
    if pad_guitar_out is not None:
        duplicate = mido.MidiTrack(msg.copy() for msg in pad_guitar_out)
        set_track_name(duplicate, "PAD GUITAR")
        new_mid.tracks.append(duplicate)

    if vocals_pad_copy is not None:
        set_track_name(vocals_pad_copy, "PAD GUITAR")
        new_mid.tracks.append(vocals_pad_copy)

    out_mid.parent.mkdir(parents=True, exist_ok=True)
    new_mid.save(out_mid)

# Native decryption (Replaces fnf.py subprocess)

def decrypt_dat_to_mid(dat_path: Path) -> Path:
    """Decrypts a Fortnite Festival .dat file to a .mid file using AES ECB."""
    try:
        from Crypto.Cipher import AES
    except ImportError:
        raise RuntimeError(
            "The 'pycryptodome' library is missing. "
            "Please install it by running: pip install pycryptodome"
        )

    mid_path = dat_path.with_suffix(".mid")
    cipher = AES.new(FNF_AES_KEY, AES.MODE_ECB)

    with open(dat_path, "rb") as encfile, open(mid_path, "wb") as decfile:
        while True:
            block = encfile.read(16)
            if not block:
                break

            # If the final block is shorter than 16 bytes, pad it with null bytes
            if len(block) < 16:
                block = block.ljust(16, b'\x00')

            ptxt = cipher.decrypt(block)
            decfile.write(ptxt)

    if not mid_path.exists():
        raise RuntimeError("Failed to output decrypted .mid file.")

    return mid_path

# song.ini generation
# Edited the difficulty mapping here to match the correct instrument. Thanks to gtkirk for the help here!
def write_song_ini(song_dir: Path, title: str, artist: str, year: str, diffs: Dict[str, Any], charter: str = "Fortnite Festival Export") -> None:
    """
    Writes song.ini with Year and Difficulties.
    Mappings (I think?):
      pg -> Guitar
      pb -> Bass
      pd -> Drums
      vl -> Vocals
    """
    d_guitar = diffs.get("pg", -1)
    d_bass   = diffs.get("pb", -1)
    d_drums  = diffs.get("pd", -1)
    d_vocals = diffs.get("vl", -1)

    ini = (
        "[Song]\n"
        f"name = {title or 'Unknown Title'}\n" # you *should* be able to get the title, but juuuust in case... maybe Epic forgets to add a title?
        f"artist = {artist or 'Unknown Artist'}\n" # same goes here, Epic, if you forget this, you're a bunch of tools.
        "album = \n" # we don't get this info from the API, so not much I can do here... though I was thinking of maybe looking it up somehow via an API? idk, too much work for rn
        "genre = \n" # same thing here, not provided by the API and I don't have an easy way to look it up, so leaving blank for now
        f"year = {year}\n"
        f"charter = {charter}\n"
        "icon = festival\n"
        "delay = 0\n"
        "song_length = 0\n"
        "preview_start_time = 0\n"
        f"diff_guitar = {d_guitar}\n"
        f"diff_bass = {d_bass}\n"
        f"diff_drums = {d_drums}\n"
        f"diff_vocals = {d_vocals}\n"
    )
    (song_dir / "song.ini").write_text(ini, encoding="utf-8")

# blurlconvert + audio

def run_blurlconvert(exe: Path, song_dir: Path) -> None:
    """
    Runs blurlconvert with cwd=exe_dir.
    Moves the resulting 'master_audio.mp4' from exe_dir to song_dir.
    """
    exe_dir = exe.parent
    master_blurl = song_dir / "master.blurl"

    # Clean slate in exe dir
    generated_audio = exe_dir / "master_audio.mp4"
    if generated_audio.exists():
        generated_audio.unlink()

    if not master_blurl.exists():
        raise FileNotFoundError(f"master.blurl not found in {song_dir}")

    # Run the tool
    cmd = [str(exe), str(master_blurl.resolve()), str(master_blurl.resolve())]
    p = subprocess.run(cmd, cwd=str(exe_dir), text=True, capture_output=True,
                       creationflags=CREATE_NO_WINDOW)

    out = (p.stdout or "").strip()
    err = (p.stderr or "").strip()

    if out: tqdm.write(out)
    if err: tqdm.write(err)

    if p.returncode != 0:
        raise RuntimeError(f"blurlconvert exited with {p.returncode}")

    # Move file
    target_audio = song_dir / "master_audio.mp4"
    if generated_audio.exists():
        shutil.move(str(generated_audio), str(target_audio))
    else:
        raise RuntimeError("blurlconvert ran but 'master_audio.mp4' was not created.")


def find_audio(song_dir: Path) -> Path:
    master_audio = song_dir / "master_audio.mp4"
    if master_audio.exists():
        return master_audio

    candidates = []
    for ext in (".mp4", ".m4a", ".wav", ".ogg", ".aac"):
        candidates.extend(song_dir.glob(f"*{ext}"))

    if not candidates:
        raise RuntimeError("No audio output found")

    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def split_10ch(audio: Path, out_dir: Path, q: str = "6") -> None:
    require_ffmpeg()

    # FFmpeg filter_complex to split 10 channels into 5 stereo pairs:
    fc = (
        "[0:a]asplit=5[in1][in2][in3][in4][in5];"
        "[in1]pan=stereo|c0=c0|c1=c1[drums];"
        "[in2]pan=stereo|c0=c2|c1=c3[bass];"
        "[in3]pan=stereo|c0=c4|c1=c5[lead];"
        "[in4]pan=stereo|c0=c6|c1=c7[vocals];"
        "[in5]pan=stereo|c0=c8|c1=c9[song]"
    )

    # Note: stdout/stderr was suppressed to keep tqdm bar clean.
    # On error, check=True raises CalledProcessError.
    subprocess.run([
        "ffmpeg", "-y",
        "-i", str(audio),
        "-filter_complex", fc,
        "-map", "[drums]",  "-c:a", "libvorbis", "-q:a", q, str(out_dir / "drums.ogg"),
        "-map", "[bass]",   "-c:a", "libvorbis", "-q:a", q, str(out_dir / "bass.ogg"),
        "-map", "[lead]",   "-c:a", "libvorbis", "-q:a", q, str(out_dir / "guitar.ogg"),
        "-map", "[vocals]", "-c:a", "libvorbis", "-q:a", q, str(out_dir / "vocals.ogg"),
        "-map", "[song]",   "-c:a", "libvorbis", "-q:a", q, str(out_dir / "song.ogg"),
    ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
       creationflags=CREATE_NO_WINDOW)


# ----------------------------
# Main
# ----------------------------

def is_song_complete(song_dir: Path) -> bool:
    """
    Returns True if the folder has song.ini, notes.mid,
    and all 5 audio stems (ogg).
    """
    required_files = [
        "song.ini",
        "notes.mid",
        "drums.ogg",
        "bass.ogg",
        "guitar.ogg",
        "vocals.ogg",
        "song.ogg"
    ]
    for fname in required_files:
        if not (song_dir / fname).exists():
            return False
    return True


def main():
    ap = argparse.ArgumentParser(description="Export Fortnite Festival -> Clone Hero/YARG folders")
    ap.add_argument("--blurl-exe", required=True, type=Path, help="Path to blurlconvert.exe")
    ap.add_argument("--out", type=Path, default=Path("FestivalExport"))
    ap.add_argument("--limit", type=int, default=0, help="Process only N songs (0 = all)")
    ap.add_argument("--skip-audio", action="store_true", help="Only do MIDI/song.ini (no audio)")
    ap.add_argument("--pad", action="store_true",
                    help="Export the pad (gamepad) charts instead of the plastic instrument charts")
    ap.add_argument("--stsuite", action="store_true",
                    help="STSuite layout: pad guitar under PAD GUITAR, plastic charts in the PART slots")
    ap.add_argument("--pad-guitar", action="store_true",
                    help="Keep everything: pad guitar takes the PART GUITAR slot for Stage Tour, "
                         "all pro/plastic instruments still convert, nothing is deleted")
    ap.add_argument("--pro", default="guitar,bass,drums,vocals",
                    help="Pro (plastic) parts to include: comma list of guitar,bass,drums,vocals, or none")
    ap.add_argument("--tap", default="none",
                    help="Tap entries to write: comma list of guitar,bass,drums,vocals, or none")
    ap.add_argument("--oggq", default="6", help="Vorbis quality 0-10 (default 6)")
    ap.add_argument("--keep-intermediates", action="store_true",
                    help="Keep master.blurl + master_audio.mp4 (and decrypted .mid/.dat)")
    ap.add_argument("--progress", action="store_true",
                    help="Print [[PF_PROGRESS]] done/total lines for a GUI progress bar")
    ap.add_argument("--only-file", type=Path, default=None,
                    help="Only convert the songs whose feed keys are listed in this file (one per line)")
    args = ap.parse_args()

    args.blurl_exe = args.blurl_exe.resolve()
    args.out = args.out.resolve()
    # Library layout: Pro entries live directly in --out (no label).
    # Each selected Tap part gets a sibling root named
    # "<base> - Tap <Part>", where <base> is the --out folder name.
    base = args.out.name

    def _parse_parts(spec):
        if spec.strip().lower() in ("", "none"):
            return set()
        return {p.strip().lower() for p in spec.split(",") if p.strip()}

    pro_wanted = _parse_parts(args.pro)
    tap_wanted = _parse_parts(args.tap)
    selected_taps = tuple(x for x in TAP_PARTS if x[1].lower() in tap_wanted)
    # A single selected Tap part shares the library folder itself; two or
    # more each get a sibling root "<base> - Tap <Part>".
    single_tap = len(selected_taps) == 1
    if single_tap:
        tap_roots = {part: args.out for _src, part in selected_taps}
    else:
        tap_roots = {part: (args.out.parent / f"{base} - Tap {part}").resolve()
                     for _src, part in selected_taps}
    args.out.mkdir(parents=True, exist_ok=True)

    # The done-marker records the exact selection a song was converted
    # with, so changing the ticks re-does the chart side (never audio).
    marker_text = "pro={};tap={}\n".format(
        ",".join(sorted(pro_wanted)) or "none",
        ",".join(sorted(tap_wanted)) or "none")

    def _marker_ok(song_dir):
        try:
            return (song_dir / DONE_MARKER).read_text(encoding="utf-8") == marker_text
        except Exception:
            return False

    def _tap_entries(display_name):
        # In single-Tap mode the entries share the library folder with
        # the Pro entries, so their song folders carry a " (Tap)" tag to
        # stay distinct; in per-part roots the plain name is enough.
        name = display_name + " (Tap)" if single_tap else display_name
        return [(src, tap_roots[part] / sanitize_folder_name(name))
                for src, part in selected_taps]

    def _wanted_entry_folders(display_name):
        return [folder for _src, folder in _tap_entries(display_name)]

    def _maybe_remove_main(d):
        # No Pro parts selected: the main folder was only the processing
        # home for this song; the Tap entries carry their own copies.
        if args.stsuite and not pro_wanted:
            shutil.rmtree(d, ignore_errors=True)

    full_lookup: Dict[str, str] = {}
    title_only_lookup: Dict[str, str] = {}
    vuid_to_desc: Dict[str, str] = {}

    if not args.skip_audio:
        print("Loading blurl archive README…")
        full_lookup, title_only_lookup, vuid_to_desc = build_vuid_maps()
        print(f"Loaded {len(full_lookup)} main song entries; {len(title_only_lookup)} unique title-only entries.")

    print("Fetching spark-tracks…")
    data = requests.get(SPARK_TRACKS_URL, timeout=60).json()

    all_entries = list(iter_track_entries(data))
    if args.only_file is not None:
        wanted = {ln.strip() for ln in
                  args.only_file.read_text(encoding="utf-8").splitlines() if ln.strip()}
        all_entries = [e for e in all_entries if e[0] in wanted]
        print(f"Song picker: converting {len(all_entries)} selected song(s).")
    if args.limit and args.limit > 0:
        all_entries = all_entries[:args.limit]

    failures = 0
    skipped = 0

    pbar = tqdm(all_entries, unit="song")

    for song_idx, (song_key, track) in enumerate(pbar):
        if CANCEL_REQUESTED:
            tqdm.write("— Cancel requested — stopping here. "
                       "Everything finished so far stays in your library.")
            break
        if args.progress:
            print(f"[[PF_PROGRESS]] {song_idx}/{len(all_entries)}", flush=True)
        artist = first_str(track, ("an", "artist", "artistName", "artist_name", "ar"))
        title  = first_str(track, ("tt", "title", "name", "sn"))
        if not title:
            title = song_key

        display = f"{artist} - {title}" if artist else title
        pbar.set_description(f"Processing: {display[:30]}")

        folder_display = display
        song_dir = args.out / sanitize_folder_name(folder_display)

        #  -- Skip check function --
        # Skips song from being downloaded if the folder is 100% complete (MIDI + 5 stems + INI + image).
        if song_dir.exists() and is_song_complete(song_dir):
            stale = args.stsuite and (not _marker_ok(song_dir) or not ini_has_charter(song_dir / "song.ini", STSUITE_CHARTER))
            wanted_folders = _wanted_entry_folders(display) if args.stsuite else []
            missing = [f for f in wanted_folders if not is_song_complete(f)]
            if stale or missing:
                # Complete under an older layout, the ini/extras need
                # fixing, or entries the user now wants (e.g. Tap parts)
                # are missing: refresh metadata and build what's missing;
                # audio stems are already converted, never redone.
                try:
                    year = str(track.get("ry", ""))
                    diffs = track.get("in", {})
                    write_song_ini(song_dir, title=title, artist=artist or "", year=year, diffs=diffs, charter=STSUITE_CHARTER)
                    need_midi = (not _marker_ok(song_dir)) or any(not f.exists() for f in missing)
                    mid_path = None
                    dat_path = None
                    if need_midi:
                        dat_url = track.get("mu")
                        if not dat_url:
                            raise RuntimeError("No 'mu' (MIDI DAT URL) in track JSON")
                        dat_path = song_dir / Path(dat_url.split("?")[0]).name
                        if not dat_path.exists():
                            download_file(dat_url, dat_path)
                        mid_path = decrypt_dat_to_mid(dat_path)
                        if not _marker_ok(song_dir):
                            fix_midi(mid_path, song_dir / "notes.mid", stsuite=True, pro=True, pro_parts=pro_wanted)
                    if selected_taps:
                        write_stsuite_extras(mid_path, song_dir, _tap_entries(display), display, title, artist or "", year, diffs)
                    copy_stems_into(song_dir, [f for f in wanted_folders if f.exists()])
                    (song_dir / DONE_MARKER).write_text(marker_text, encoding="utf-8")
                    if not args.keep_intermediates and dat_path is not None:
                        dat_path.unlink(missing_ok=True)
                        mid_path.unlink(missing_ok=True)
                    tqdm.write(f"Refreshed (STSuite layout): {display}")
                except Exception as e:
                    failures += 1
                    tqdm.write(f"FAILED refreshing {display}: {e}")
                skipped += 1
                continue
            tqdm.write(f"Skipping (already complete): {display}")
            skipped += 1
            continue

        song_dir.mkdir(parents=True, exist_ok=True)
        if args.progress:
            print(f"[[PF_SONG]] {artist or ''}\t{title}\t{track.get('au', '')}", flush=True)
        tqdm.write(f"\n=== {display} ===")
        if song_dir.exists() and any(song_dir.iterdir()):
             tqdm.write("  Partial folder detected. Resuming...")

        try:
            # Metadata
            year = str(track.get("ry", ""))
            diffs = track.get("in", {})
            art_url = track.get("au", "")

            write_song_ini(song_dir, title=title, artist=artist or "", year=year, diffs=diffs,
                           charter=STSUITE_CHARTER if args.stsuite else "Fortnite Festival Export")

            if art_url:
                art_path = song_dir / "album.jpg"
                if not art_path.exists():
                    tqdm.write("  Downloading album art -> album.jpg")
                    download_file(art_url, art_path)

            if args.progress:
                print("[[PF_STEP]] 0.06", flush=True)

            # MIDI
            dat_url = track.get("mu")
            if not dat_url:
                raise RuntimeError("No 'mu' (MIDI DAT URL) in track JSON")

            dat_path = song_dir / Path(dat_url.split("?")[0]).name
            if not dat_path.exists():
                tqdm.write(f"  Downloading MIDI DAT -> {dat_path.name}")
                download_file(dat_url, dat_path)

            if args.progress:
                print("[[PF_STEP]] 0.16", flush=True)

            mid_path = dat_path.with_suffix(".mid")
            if not mid_path.exists():
                tqdm.write("  Decrypting DAT -> MID natively")
                mid_path = decrypt_dat_to_mid(dat_path)

            if args.progress:
                print("[[PF_STEP]] 0.26", flush=True)

            if not (song_dir / "notes.mid").exists() or (args.stsuite and not _marker_ok(song_dir)):
                tqdm.write("  Fixing MIDI -> notes.mid")
                fix_midi(mid_path, song_dir / "notes.mid", pad=args.pad, pad_guitar=args.pad_guitar, stsuite=args.stsuite, pro=args.stsuite, pro_parts=pro_wanted)

            if args.progress:
                print("[[PF_STEP]] 0.36", flush=True)

            extra_dirs = []
            if args.stsuite:
                if selected_taps:
                    extra_dirs = write_stsuite_extras(mid_path, song_dir, _tap_entries(display), display, title, artist or "", year, diffs)
                (song_dir / DONE_MARKER).write_text(marker_text, encoding="utf-8")

            if not args.keep_intermediates:
                dat_path.unlink(missing_ok=True)
                mid_path.unlink(missing_ok=True)

            # AUDIO
            if args.skip_audio:
                _maybe_remove_main(song_dir)
                continue

            vuid = None
            full_key = norm_title_for_match(display)
            if full_key in full_lookup:
                vuid = full_lookup[full_key]
            else:
                title_key = norm_title_for_match(title)
                vuid = title_only_lookup.get(title_key)

            if not vuid:
                tqdm.write("  No blurl VUID match found (skipping audio).")
                _maybe_remove_main(song_dir)
                continue

            akamai_url = AKAMAI_MASTER_BLURL_FMT.format(vuid=vuid)
            master_blurl = song_dir / "master.blurl"

            # If master.blurl exists, we assume it's good because download_file
            # now uses a .part file. If the previous run crashed, .part was deleted, so we
            # will safely redownload it now.
            if not master_blurl.exists():
                tqdm.write(f"  Downloading master.blurl via VUID {vuid}")
                download_file(akamai_url, master_blurl,
                              progress_tag="blurl" if args.progress else None)

            if args.progress:
                print("[[PF_STEP]] 0.72", flush=True)

            tqdm.write("  Running blurlconvert.exe")
            run_blurlconvert(args.blurl_exe, song_dir)

            if args.progress:
                print("[[PF_STEP]] 0.86", flush=True)

            audio_out = find_audio(song_dir)
            tqdm.write("  Splitting 10ch audio -> stems (ffmpeg)")
            split_10ch(audio_out, song_dir, q=args.oggq)

            if args.progress:
                print("[[PF_STEP]] 0.97", flush=True)
            if extra_dirs:
                copy_stems_into(song_dir, extra_dirs)

            # Cleanup
            if not args.keep_intermediates:
                for p in (master_blurl, song_dir / "master_audio.mp4"):
                    if p.exists():
                        p.unlink()

            _maybe_remove_main(song_dir)

            if args.progress:
                print(f"[[PF_DONE]] {artist or ''}\t{title}\t{track.get('au', '')}", flush=True)

        except Exception as e:
            failures += 1
            tqdm.write(f"FAILED: {e}")

    if args.progress:
        print(f"[[PF_PROGRESS]] {len(all_entries)}/{len(all_entries)}", flush=True)
    print(f"\nDone. Processed: {len(all_entries)}, Skipped: {skipped}, Failures: {failures}")
    print(f"Output: {args.out}")

if __name__ == "__main__":
    main()
