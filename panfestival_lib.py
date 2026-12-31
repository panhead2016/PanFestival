#!/usr/bin/env python3
"""
fest2ch.py

This tool allows you to export Fortnite Festival songs into Clone Hero / YARG / your favourite 5-fret rhythm game.
"""

import argparse
import base64
import hashlib
import json
import math
import posixpath
import re
import shutil
import struct
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple
from urllib.parse import quote, urlsplit

import requests
import mido
from tqdm import tqdm

# When bundled into a windowed EXE, keep child tools (ffmpeg)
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
# "Fortnite Festival - Tap <Part>" beside the main library folder.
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


_FESTIVAL_ICON_B64 = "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"


def festival_icon_bytes() -> bytes:
    """The Festival source icon (the circular official-logo badge).
    A festival.png sitting next to the script (or the exe) wins, so
    the art can be swapped without touching code; otherwise the
    bundled copy is used."""
    for base in (Path(__file__).resolve().parent,
                 Path(sys.executable).resolve().parent):
        try:
            cand = base / "festival.png"
            if cand.exists():
                data = cand.read_bytes()
                if data.startswith(b"\x89PNG"):
                    return data
        except Exception:
            pass
    import base64
    return base64.b64decode(_FESTIVAL_ICON_B64)


def write_festival_icon(song_dir: Path) -> None:
    """Drop festival.png into a song folder (beside its song.ini,
    which references it via icon = festival). Never overwrites."""
    try:
        target = song_dir / "festival.png"
        if not target.exists():
            target.write_bytes(festival_icon_bytes())
    except Exception:
        pass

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
    write_festival_icon(song_dir)

# --- Pure-Python AES (decrypt only) --------------------------------------
# Needed for exactly one job: unwrapping the 16-byte blurl content key
# from keys.bin (AES-ECB). The media itself is decrypted by ffmpeg.
# Tables are generated from the GF(2^8) definitions instead of pasted,
# so there is nothing to transcribe wrong. Verified against the FIPS-197
# AES-128/192/256 test vectors on 2026-12-31.

def _gf_mul(a: int, b: int) -> int:
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return p


def _gf_pow(a: int, e: int) -> int:
    r = 1
    while e:
        if e & 1:
            r = _gf_mul(r, a)
        a = _gf_mul(a, a)
        e >>= 1
    return r


def _rotl8(x: int, n: int) -> int:
    return ((x << n) | (x >> (8 - n))) & 0xFF


def _make_sboxes():
    sbox = [0] * 256
    for x in range(256):
        inv = 0 if x == 0 else _gf_pow(x, 254)
        sbox[x] = (inv ^ _rotl8(inv, 1) ^ _rotl8(inv, 2)
                   ^ _rotl8(inv, 3) ^ _rotl8(inv, 4) ^ 0x63) & 0xFF
    inv_sbox = [0] * 256
    for i, s in enumerate(sbox):
        inv_sbox[s] = i
    return sbox, inv_sbox


_SBOX, _INV_SBOX = _make_sboxes()
_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36,
         0x6C, 0xD8, 0xAB, 0x4D]


def _aes_expand_key(key: bytes):
    nk = len(key) // 4
    nr = nk + 6
    w = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    for i in range(nk, 4 * (nr + 1)):
        temp = list(w[i - 1])
        if i % nk == 0:
            temp = [_SBOX[temp[1]] ^ _RCON[i // nk - 1],
                    _SBOX[temp[2]], _SBOX[temp[3]], _SBOX[temp[0]]]
        elif nk > 6 and i % nk == 4:
            temp = [_SBOX[b] for b in temp]
        w.append([w[i - nk][j] ^ temp[j] for j in range(4)])
    return w, nr


def _aes_decrypt_block(key: bytes, block: bytes) -> bytes:
    w, nr = _aes_expand_key(bytes(key))
    s = list(block)  # column-major: s[r + 4*c]

    def add_rk(rnd):
        for c in range(4):
            for r in range(4):
                s[r + 4 * c] ^= w[4 * rnd + c][r]

    def inv_shift():
        old = list(s)
        for r in range(4):
            for c in range(4):
                s[r + 4 * c] = old[r + 4 * ((c - r) % 4)]

    def inv_sub():
        for i in range(16):
            s[i] = _INV_SBOX[s[i]]

    def inv_mix():
        for c in range(4):
            i = 4 * c
            a0, a1, a2, a3 = s[i], s[i + 1], s[i + 2], s[i + 3]
            s[i] = (_gf_mul(a0, 14) ^ _gf_mul(a1, 11)
                    ^ _gf_mul(a2, 13) ^ _gf_mul(a3, 9))
            s[i + 1] = (_gf_mul(a0, 9) ^ _gf_mul(a1, 14)
                        ^ _gf_mul(a2, 11) ^ _gf_mul(a3, 13))
            s[i + 2] = (_gf_mul(a0, 13) ^ _gf_mul(a1, 9)
                        ^ _gf_mul(a2, 14) ^ _gf_mul(a3, 11))
            s[i + 3] = (_gf_mul(a0, 11) ^ _gf_mul(a1, 13)
                        ^ _gf_mul(a2, 9) ^ _gf_mul(a3, 14))

    add_rk(nr)
    for rnd in range(nr - 1, 0, -1):
        inv_shift()
        inv_sub()
        add_rk(rnd)
        inv_mix()
    inv_shift()
    inv_sub()
    add_rk(0)
    return bytes(s)


def _aes_ecb_decrypt(key: bytes, data: bytes) -> bytes:
    if len(data) % 16:
        raise ValueError("ECB input must be a multiple of 16 bytes")
    return b"".join(_aes_decrypt_block(key, data[i:i + 16])
                    for i in range(0, len(data), 16))


# --- Native blurl decryption (replaces the blurlconvert.exe tool) --------
# Ported 2026-12-31 from blurlconvert's published Go source, at Dalton's
# direction: Windows Defender convicts the unsigned third-party exe by
# hash (WinError 225, then outright quarantine), which stranded every
# user who doesn't know the Protection-history allow dance. The tool's
# whole job was: read the .blurl manifest, unwrap the CENC key from
# keys.bin (MD5 + AES-ECB), download the DASH media and hand it to
# ffmpeg -decryption_key. PanFestival already ships ffmpeg, so the port
# is small — and after it, the app bundles no flagged binary at all.

def _parse_blurl_manifest(path: Path) -> Dict[str, Any]:
    raw = path.read_bytes()
    return json.loads(zlib.decompress(raw[8:]))


def _unwrap_blurl_key(ev_b64: str, keys_bin: Path) -> Optional[bytes]:
    """Envelope: byte0=1, byte2=nonce length, nonce at [5:5+len], then a
    16-byte wrapped key. keys.bin is 52-byte records; the record whose
    MD5(rec[0:4] + nonce) starts with rec[4] holds the unwrapping key
    (AES-256) at rec[20:52]."""
    try:
        ev = base64.b64decode(ev_b64)
    except Exception:
        return None
    if len(ev) < 5 or ev[0] != 1:
        return None
    nlen = ev[2]
    if len(ev) < 5 + nlen + 16:
        return None
    nonce = ev[5:5 + nlen]
    wrapped = ev[5 + nlen:5 + nlen + 16]
    try:
        data = keys_bin.read_bytes()
    except OSError:
        return None
    for off in range(0, len(data) - 51, 52):
        rec = data[off:off + 52]
        if hashlib.md5(rec[0:4] + nonce).digest()[0] == rec[4]:
            return _aes_ecb_decrypt(rec[20:52], wrapped)
    return None


def _dedupe_url_path(url: str) -> str:
    # Port of blurlconvert's RemoveDuplicateUUIDPath: drop repeated
    # non-empty path segments (the CDN sometimes doubles the UUID dir).
    parts = urlsplit(url)
    seen = set()
    kept = []
    for seg in parts.path.split("/"):
        if seg and seg in seen:
            continue
        if seg:
            seen.add(seg)
        kept.append(seg)
    return parts._replace(path="/".join(kept)).geturl()


def _url_base(url: str) -> str:
    parts = urlsplit(url)
    base = posixpath.dirname(parts.path)
    if base == "/":
        base = ""
    return f"{parts.scheme}://{parts.netloc}{base}/"


def _mpd_children(el, name):
    return [c for c in el if c.tag.rsplit("}", 1)[-1] == name]


def _mpd_child(el, name):
    for c in el:
        if c.tag.rsplit("}", 1)[-1] == name:
            return c
    return None


def _parse_mpd(text: str):
    # Epic's MPDs play fast and loose with XML namespaces (empty
    # xmlns:xsi="" undeclarations, prefixed attributes) that expat
    # refuses but Go's lax parser tolerated. The walk below is
    # local-name based, so strip ALL namespace machinery first:
    # xmlns declarations, prefixed attributes, and tag prefixes.
    text = re.sub(r'\sxmlns(:\w+)?="[^"]*"', "", text)
    text = re.sub(r'\s\w+:\w+="[^"]*"', "", text)
    text = re.sub(r"<(/?)\w+:", r"<\1", text)
    root = ET.fromstring(text)
    duration = root.get("mediaPresentationDuration", "")
    period = _mpd_child(root, "Period")
    sets = []
    if period is not None:
        for aset in _mpd_children(period, "AdaptationSet"):
            set_st = _mpd_child(aset, "SegmentTemplate")
            reps = []
            for rep in _mpd_children(aset, "Representation"):
                st = _mpd_child(rep, "SegmentTemplate")
                if st is None:
                    st = set_st
                base_el = _mpd_child(rep, "BaseURL")
                try:
                    bw = int(rep.get("bandwidth", "0"))
                except ValueError:
                    bw = 0
                reps.append({
                    "id": rep.get("id", ""),
                    "bandwidth": bw,
                    "base_url": ((base_el.text or "").strip()
                                 if base_el is not None else ""),
                    "seg_duration": (st.get("duration", "")
                                     if st is not None else ""),
                    "seg_timescale": (st.get("timescale", "")
                                      if st is not None else ""),
                    "seg_init": (st.get("initialization", "")
                                 if st is not None else ""),
                })
            sets.append({"content_type": aset.get("contentType", ""),
                         "reps": reps})
    return duration, sets


def _iso_duration_seconds(text: str) -> float:
    # MPD durations look like PT0H3M33.600S.
    m = re.fullmatch(
        r"PT(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?",
        (text or "").strip())
    if not m:
        return 0.0
    h, mi, s = (float(g) if g else 0.0 for g in m.groups())
    return h * 3600 + mi * 60 + s


def _ffmpeg_decrypt_copy(src: Path, dst: Path,
                         key: Optional[bytes]) -> None:
    cmd = ["ffmpeg"]
    if key:
        cmd += ["-decryption_key", key.hex()]
    cmd += ["-i", str(src), "-c", "copy", "-y", str(dst)]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)


def produce_master_audio(song_dir: Path, keys_bin: Path,
                         progress: bool = False) -> None:
    """Native replacement for the blurlconvert.exe subprocess: turns
    song_dir/master.blurl into song_dir/master_audio.mp4 (decrypted)."""
    master_blurl = song_dir / "master.blurl"
    if not master_blurl.exists():
        raise FileNotFoundError(f"master.blurl not found in {song_dir}")
    manifest = _parse_blurl_manifest(master_blurl)
    playlists = manifest.get("playlists") or []
    if not playlists:
        raise RuntimeError("blurl manifest has no playlists")
    media_page = str(playlists[0].get("url", ""))
    if not media_page:
        raise RuntimeError("blurl manifest playlist has no URL")

    key = None
    ev = manifest.get("ev")
    if ev:
        key = _unwrap_blurl_key(str(ev), keys_bin)
        if key is None:
            raise RuntimeError(
                "could not unwrap the blurl key from keys.bin")

    mpd_url = _dedupe_url_path(media_page)
    duration, sets = _parse_mpd(download_text(mpd_url))
    if not sets or not sets[0]["reps"]:
        raise RuntimeError("blurl MPD has no representations")
    base = _url_base(mpd_url)
    out = song_dir / "master_audio.mp4"

    if sets[0]["reps"][0]["seg_duration"] == "":
        # Single-file DASH (how current Festival audio ships): grab the
        # highest-bandwidth representation whole, let ffmpeg decrypt it.
        best = None
        for rep in sets[0]["reps"]:
            if rep["base_url"] and (best is None
                                    or rep["bandwidth"] > best["bandwidth"]):
                best = rep
        if best is None:
            raise RuntimeError(
                "blurl MPD has no downloadable representation")
        tmp = song_dir / "master_single.mp4"
        try:
            download_file(base + best["base_url"], tmp,
                          progress_tag="blurl" if progress else None)
            _ffmpeg_decrypt_copy(tmp, out, key)
        finally:
            if tmp.exists():
                tmp.unlink()
    else:
        # Segmented DASH (older manifests): concatenate init + segments
        # in index order, then decrypt the assembled file the same way.
        # (blurlconvert merged a video set in when one existed;
        # PanFestival is audio-only, so the audio set is all we take.)
        aset = next((s for s in sets if s["content_type"] == "audio"),
                    sets[0])
        rep = aset["reps"][0]
        seg_dur = int(rep["seg_duration"] or "0")
        timescale = int(rep["seg_timescale"] or "1")
        total = _iso_duration_seconds(duration)
        count = (math.ceil(total / (seg_dur / timescale))
                 if seg_dur else 0)
        if count <= 0:
            raise RuntimeError("blurl MPD duration/segments are invalid")
        init_name = rep["seg_init"].replace("$RepresentationID$",
                                             rep["id"])
        if init_name == "init_0.mp4":
            def seg_name(i):
                return f"segment_0_{i}.m4s"
        else:
            stem = init_name
            if stem.startswith("init_"):
                stem = stem[5:]
            stem = stem.replace(f"_{rep['id']}.mp4", "")

            def seg_name(i):
                return f"segment_{stem}_{rep['id']}_{i}.m4s"
        parts_dir = song_dir / "_blurl_parts"
        assembled = song_dir / "_blurl_assembled.mp4"
        try:
            download_file(base + init_name, parts_dir / init_name)
            with open(assembled, "wb") as out_f:
                with open(parts_dir / init_name, "rb") as init_f:
                    shutil.copyfileobj(init_f, out_f)
                for i in range(1, count + 1):
                    seg_path = parts_dir / seg_name(i)
                    download_file(base + seg_name(i), seg_path)
                    with open(seg_path, "rb") as seg_f:
                        shutil.copyfileobj(seg_f, out_f)
            _ffmpeg_decrypt_copy(assembled, out, key)
        finally:
            if assembled.exists():
                assembled.unlink()
            if parts_dir.exists():
                shutil.rmtree(parts_dir, ignore_errors=True)
    if not out.exists():
        raise RuntimeError(
            "blurl decryption ran but 'master_audio.mp4' was not created.")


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
# FNFestivaltoRB fallback
#
# Songs with no blurl VUID (brand-new Jam Tracks the archive hasn't
# indexed yet, e.g. Kill Bill) can still get real audio: the
# FNFestivaltoRB project publishes Rock Band CON packages built from
# the same Festival data. The fallback downloads the song's CON,
# extracts its .mogg + songs.dta from the STFS container, and splits
# the mogg using the channel layout the dta itself declares — so the
# stems are the converter's own, not a guessed layout.
# ----------------------------

FNRB_RAW = "https://raw.githubusercontent.com/FEStoRB/FNFestivaltoRB/main"
# Hand-authored conversions first, then returning songs, then the
# Onyx autogens (widest coverage).
FNRB_FOLDERS = ("fest_full_conversions", "fest_returning_songs",
                "fest_basic_conversions")


class _StfsError(Exception):
    pass


class _StfsPackage:
    """Minimal read-only STFS (CON/LIVE/PIRS) reader.

    Layout per the Free60 STFS documentation, verified against real
    FNFestivaltoRB packages: volume descriptor @ 0x379, file table
    block count LE16 @ 0x37C, first block LE24 @ 0x37E; data base
    0xC000, 0x1000-byte blocks, one level-0 hash table per 0xAA data
    blocks (two copies when the header rounds to 0xA000, one when it
    rounds to 0xB000); hash entries 0x18 bytes with the next-block
    pointer BE24 at +0x15; file table entries 0x40 bytes (name 0x28,
    flags @0x28 — low 6 bits name length, 0x80 directory — blocks
    LE24 @0x29, first block LE24 @0x2F, parent BE16 @0x32, size
    BE32 @0x34).
    """

    _BLOCK = 0x1000
    _PER_L0 = 0xAA
    _PER_L1 = 0x70E4
    _END = 0xFFFFFF
    _BASE = 0xC000

    def __init__(self, data: bytes):
        if len(data) < self._BASE:
            raise _StfsError("file too small for an STFS package")
        if data[:4] not in (b"CON ", b"LIVE", b"PIRS"):
            raise _StfsError(f"bad magic {data[:4]!r}")
        self.data = data
        header_size = struct.unpack_from(">I", data, 0x340)[0]
        self._table_count = struct.unpack_from("<H", data, 0x37C)[0]
        self._table_first = int.from_bytes(data[0x37E:0x381], "little")
        rounded = (header_size + 0xFFF) & ~0xFFF
        self._shift = 0 if rounded == 0xB000 else 1
        self.entries = self._read_file_table()

    def _fix_block(self, block: int) -> int:
        adj = 0
        if block >= self._PER_L0:
            adj += ((block // self._PER_L0) + 1) << self._shift
        if block >= self._PER_L1:
            adj += ((block // self._PER_L1) + 1) << self._shift
        return block + adj

    def _read_block(self, block: int) -> bytes:
        off = self._BASE + self._fix_block(block) * self._BLOCK
        chunk = self.data[off:off + self._BLOCK]
        if len(chunk) < self._BLOCK:
            chunk = chunk + b"\x00" * (self._BLOCK - len(chunk))
        return chunk

    def _next_block(self, block: int) -> int:
        table = (self._fix_block(block) - (block % self._PER_L0)
                 - (1 << self._shift))
        off = (self._BASE + table * self._BLOCK
               + (block % self._PER_L0) * 0x18 + 0x15)
        if off < 0 or off + 3 > len(self.data):
            return self._END
        return int.from_bytes(self.data[off:off + 3], "big")

    def _read_file_table(self):
        raw = []
        block = self._table_first
        seen = 0
        while block != self._END and seen < self._table_count:
            blk = self._read_block(block)
            for i in range(0, self._BLOCK, 0x40):
                rec = blk[i:i + 0x40]
                flags = rec[0x28]
                name_len = flags & 0x3F
                if name_len == 0:
                    continue
                name = rec[:name_len].decode("utf-8", "replace")
                raw.append((
                    name,
                    struct.unpack_from(">h", rec, 0x32)[0],
                    struct.unpack_from(">I", rec, 0x34)[0],
                    int.from_bytes(rec[0x2F:0x32], "little"),
                    int.from_bytes(rec[0x29:0x2C], "little"),
                    bool(flags & 0x80),
                ))
            seen += 1
            block = self._next_block(block)
        entries = []
        for name, parent, size, first, count, is_dir in raw:
            parts = [name]
            p = parent
            guard = 0
            while 0 <= p < len(raw) and guard < 32:
                parts.append(raw[p][0])
                p = raw[p][1]
                guard += 1
            entries.append({
                "path": "/".join(reversed(parts)),
                "size": size, "first": first, "count": count,
                "is_dir": is_dir,
            })
        return entries

    def find(self, suffix: str):
        suffix = suffix.lower()
        for e in self.entries:
            if not e["is_dir"] and e["path"].lower().endswith(suffix):
                return e
        return None

    def read_file(self, entry) -> bytes:
        out = bytearray()
        block = entry["first"]
        remaining = entry["size"]
        steps = 0
        while remaining > 0 and block != self._END:
            chunk = self._read_block(block)
            take = min(self._BLOCK, remaining)
            out += chunk[:take]
            remaining -= take
            steps += 1
            if steps > entry["count"] + 2:
                raise _StfsError(f"block chain overrun on {entry['path']}")
            block = self._next_block(block)
        if remaining > 0:
            raise _StfsError(f"short read on {entry['path']}")
        return bytes(out)


def _vorbis_info(mogg: bytes) -> Tuple[int, int]:
    """(channels, sample rate) from the Vorbis ID header inside a mogg."""
    j = mogg.find(b"\x01vorbis")
    if j < 0:
        raise ValueError("no Vorbis stream found in mogg")
    return mogg[j + 11], struct.unpack_from("<I", mogg, j + 12)[0]


def _strip_mogg_header(mogg: bytes) -> bytes:
    """Cut a mogg's binary header, leaving the raw Ogg stream.

    ffmpeg's Ogg demuxer refuses the header bytes outright. The
    header's second uint32 is the offset where the Ogg stream starts
    (verified on real FNFestivaltoRB moggs); fall back to scanning
    for the first OggS capture pattern."""
    if mogg[:4] == b"OggS":
        return mogg
    if len(mogg) >= 8:
        off = struct.unpack_from("<I", mogg, 4)[0]
        if 0 < off < len(mogg) and mogg[off:off + 4] == b"OggS":
            return mogg[off:]
    i = mogg.find(b"OggS")
    return mogg[i:] if i > 0 else mogg


def _parse_dta_tracks(dta: bytes) -> Dict[str, list]:
    """Channel lists per part from a songs.dta (tracks ...) block."""
    text = dta.decode("utf-8-sig", "replace")
    idx = text.find("(tracks")
    window = text[idx:idx + 900] if idx >= 0 else text
    tracks: Dict[str, list] = {}
    for part, chans in re.findall(
            r"\((drum|bass|guitar|vocals|keys)\s+\(([\d ]+)\)\)", window):
        tracks[part] = [int(c) for c in chans.split()]
    return tracks


def _pan_expr(channels) -> str:
    """ffmpeg pan filter body folding a channel list down to stereo."""
    if len(channels) == 1:
        c = channels[0]
        return f"pan=stereo|c0=c{c}|c1=c{c}"
    if len(channels) == 2:
        return f"pan=stereo|c0=c{channels[0]}|c1=c{channels[1]}"
    left, right = channels[0::2], channels[1::2]
    lw = 1.0 / len(left)
    rw = 1.0 / len(right) if right else 0.0
    l_expr = "+".join(f"{lw:.4f}*c{c}" for c in left)
    r_expr = ("+".join(f"{rw:.4f}*c{c}" for c in right)
              if right else f"{lw:.4f}*c{left[0]}")
    return f"pan=stereo|c0={l_expr}|c1={r_expr}"


def _ffmpeg_duration(path: Path) -> Optional[float]:
    try:
        r = subprocess.run(["ffmpeg", "-i", str(path)], check=False,
                           capture_output=True, text=True,
                           creationflags=CREATE_NO_WINDOW)
        m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr or "")
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return None


def _split_mogg(mogg: Path, tracks: Dict[str, list], total_channels: int,
                out_dir: Path, q: str = "6") -> None:
    """Split a CON mogg into the five CH stems using the dta's own
    channel map. Channels the dta assigns to none of the four parts
    (keys, crowd, backing) become song.ogg; a part the dta doesn't
    have becomes a silent stem of the right length."""
    require_ffmpeg()
    graph: Dict[str, list] = {}
    for part, stem in (("drum", "drums"), ("bass", "bass"),
                       ("guitar", "guitar"), ("vocals", "vocals")):
        if tracks.get(part):
            graph[stem] = tracks[part]
    used = set()
    for chans in graph.values():
        used.update(chans)
    backing = [c for c in range(total_channels) if c not in used]
    if backing:
        graph["song"] = backing
    if not graph:
        raise ValueError("dta declares no usable channels")

    names = list(graph.keys())
    if len(names) == 1:
        fc = f"[0:a]{_pan_expr(graph[names[0]])}[{names[0]}]"
    else:
        fc = "[0:a]asplit={}".format(len(names)) + "".join(
            f"[g{i}]" for i in range(len(names)))
        for i, name in enumerate(names):
            fc += f";[g{i}]{_pan_expr(graph[name])}[{name}]"
    cmd = ["ffmpeg", "-y", "-i", str(mogg), "-filter_complex", fc]
    for name in names:
        cmd += ["-map", f"[{name}]", "-c:a", "libvorbis", "-q:a", q,
                str(out_dir / f"{name}.ogg")]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)

    # Silent stems for anything the graph didn't produce.
    missing = [s for s in ("drums", "bass", "guitar", "vocals", "song")
               if s not in graph]
    if missing:
        dur = None
        for name in names:
            dur = _ffmpeg_duration(out_dir / f"{name}.ogg")
            if dur:
                break
        if not dur:
            raise ValueError("could not size the silent stems")
        for stem in missing:
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i",
                 "anullsrc=r=44100:cl=stereo", "-t", f"{dur:.2f}",
                 "-c:a", "libvorbis", "-q:a", q, str(out_dir / f"{stem}.ogg")],
                check=True, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)


def fnrb_audio(song_dir: Path, display: str, args) -> bool:
    """Try to produce the five stems for a no-VUID song from its
    FNFestivaltoRB CON. Returns True when the stems are in song_dir."""
    names = [display]
    cleaned = re.sub(r'[\\/:*?"<>|]', "", display).strip()
    if cleaned and cleaned != display:
        names.append(cleaned)
    con_path = song_dir / "_fnrb.con"
    mogg_path = song_dir / "_fnrb.mogg"
    try:
        url = None
        for name in names:
            for folder in FNRB_FOLDERS:
                cand = f"{FNRB_RAW}/{folder}/{quote(name, safe='')}"
                try:
                    head = requests.head(cand, timeout=15,
                                         allow_redirects=True,
                                         headers={"User-Agent": "PanFestival"})
                except Exception:
                    continue
                if head.status_code == 200:
                    url = cand
                    break
            if url:
                break
        if not url:
            return False
        tqdm.write("  Found on FNFestivaltoRB — downloading its CON…")
        download_file(url, con_path)
        pkg = _StfsPackage(con_path.read_bytes())
        mogg_entry = pkg.find(".mogg")
        if mogg_entry is None:
            return False
        mogg = _strip_mogg_header(pkg.read_file(mogg_entry))
        channels, _rate = _vorbis_info(mogg)
        tracks: Dict[str, list] = {}
        dta_entry = pkg.find("songs.dta")
        if dta_entry is not None:
            tracks = _parse_dta_tracks(pkg.read_file(dta_entry))
        if not tracks:
            if channels != 10:
                return False
            # No usable dta: Festival moggs are always laid out
            # drums/bass/guitar/vocals/backing as stereo pairs.
            tracks = {"drum": [0, 1], "bass": [2, 3],
                      "guitar": [4, 5], "vocals": [6, 7]}
        mogg_path.write_bytes(mogg)
        if args.progress:
            print("[[PF_STEP]] 0.72", flush=True)
        _split_mogg(mogg_path, tracks, channels, song_dir, q=args.oggq)
        for stem in ("drums", "bass", "guitar", "vocals", "song"):
            f = song_dir / f"{stem}.ogg"
            if not f.exists() or f.stat().st_size < 1000:
                return False
        if args.progress:
            print("[[PF_STEP]] 0.97", flush=True)
        return True
    except Exception as e:
        tqdm.write(f"  FNFestivaltoRB fallback failed: {e}")
        return False
    finally:
        if not args.keep_intermediates:
            con_path.unlink(missing_ok=True)
            mogg_path.unlink(missing_ok=True)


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
    ap.add_argument("--blurl-exe", type=Path, default=None,
                    help="Legacy: blurlconvert.exe path (unused since the "
                         "native port; only its folder still locates keys.bin)")
    ap.add_argument("--keys-bin", type=Path, default=None,
                    help="Path to keys.bin (blurl key store)")
    ap.add_argument("--tap-layout", choices=("inside", "parent"),
                    default="inside",
                    help="Where multi-part Tap library folders go: "
                         "inside the --out folder, or beside it in the "
                         "parent folder (the pre-1.0.2 behavior)")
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

    if args.keys_bin is not None:
        args.keys_bin = args.keys_bin.resolve()
    elif args.blurl_exe is not None:
        args.keys_bin = (args.blurl_exe.resolve().parent / "keys.bin")
    else:
        args.keys_bin = Path("keys.bin").resolve()
    args.out = args.out.resolve()
    # Library layout: Pro entries live directly in --out (no label).
    # Each selected Tap part gets its own root named
    # "Fortnite Festival - Tap <Part>" — a fixed name, never inherited
    # from the --out folder's own name (Dalton, 2026-12-31: a library
    # called "Fortnite Festival (Arcade - Guitar)" produced siblings
    # like "Fortnite Festival (Arcade - Guitar) - Tap Bass", which he
    # did not want). The roots go inside --out by default; --tap-layout
    # parent restores the old beside-the-folder placement. The GUI asks
    # the user which they want (and can remember the answer).

    def _parse_parts(spec):
        if spec.strip().lower() in ("", "none"):
            return set()
        return {p.strip().lower() for p in spec.split(",") if p.strip()}

    pro_wanted = _parse_parts(args.pro)
    tap_wanted = _parse_parts(args.tap)
    selected_taps = tuple(x for x in TAP_PARTS if x[1].lower() in tap_wanted)
    # A single selected Tap part shares the library folder itself; two
    # or more each get their own "Fortnite Festival - Tap <Part>" root,
    # placed per --tap-layout.
    single_tap = len(selected_taps) == 1
    if single_tap:
        tap_roots = {part: args.out for _src, part in selected_taps}
    elif args.tap_layout == "inside":
        tap_roots = {part: (args.out / f"Fortnite Festival - Tap {part}").resolve()
                     for _src, part in selected_taps}
    else:
        tap_roots = {part: (args.out.parent / f"Fortnite Festival - Tap {part}").resolve()
                     for _src, part in selected_taps}
    args.out.mkdir(parents=True, exist_ok=True)

    # The done-marker records the exact selection a song was converted
    # with, so changing the ticks re-does the chart side (never audio).
    # The Tap layout is in there too: switching where the Tap folders
    # live re-runs the (audio-free) refresh so the copies land in the
    # new roots instead of the songs just being skipped.
    marker_text = "pro={};tap={};layout={}\n".format(
        ",".join(sorted(pro_wanted)) or "none",
        ",".join(sorted(tap_wanted)) or "none",
        args.tap_layout)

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
                    if args.progress:
                        print(f"[[PF_SKIP]] {artist or ''}\t{title}\t{track.get('au', '')}\t{song_dir}\trefreshed", flush=True)
                except Exception as e:
                    failures += 1
                    tqdm.write(f"FAILED refreshing {display}: {e}")
                skipped += 1
                continue
            # Backfill the bundled icon into folders converted before
            # it shipped (they skip the full pipeline below).
            write_festival_icon(song_dir)
            for _f in wanted_folders:
                write_festival_icon(_f)
            tqdm.write(f"Skipping (already complete): {display}")
            if args.progress:
                dest = song_dir
                if not dest.exists():
                    dest = next((f for f in wanted_folders if f.exists()), song_dir)
                print(f"[[PF_SKIP]] {artist or ''}\t{title}\t{track.get('au', '')}\t{dest}\tskipped", flush=True)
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
                tqdm.write("  No blurl VUID match found — trying the FNFestivaltoRB fallback…")
                if fnrb_audio(song_dir, display, args):
                    tqdm.write("  Audio recovered via FNFestivaltoRB.")
                    if extra_dirs:
                        copy_stems_into(song_dir, extra_dirs)
                    _maybe_remove_main(song_dir)
                    if args.progress:
                        dest = song_dir
                        if not dest.exists() and extra_dirs:
                            dest = extra_dirs[0]
                        print(f"[[PF_DONE]] {artist or ''}\t{title}\t{track.get('au', '')}\t{dest}", flush=True)
                    continue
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

            tqdm.write("  Decrypting blurl audio (built-in)")
            produce_master_audio(song_dir, args.keys_bin,
                                 progress=args.progress)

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
                # 4th field: the folder the song actually landed in, so
                # the GUI's Recently Downloaded rows can open it. In
                # Tap-only mode the main folder is a temp home that was
                # just removed — point at the first Tap folder instead.
                dest = song_dir
                if not dest.exists() and extra_dirs:
                    dest = extra_dirs[0]
                print(f"[[PF_DONE]] {artist or ''}\t{title}\t{track.get('au', '')}\t{dest}", flush=True)

        except Exception as e:
            failures += 1
            tqdm.write(f"FAILED: {e}")

    if args.progress:
        print(f"[[PF_PROGRESS]] {len(all_entries)}/{len(all_entries)}", flush=True)
    print(f"\nDone. Processed: {len(all_entries)}, Skipped: {skipped}, Failures: {failures}")
    print(f"Output: {args.out}")

if __name__ == "__main__":
    main()
