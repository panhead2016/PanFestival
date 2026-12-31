# PanFestival

**Fortnite Festival song converter — for Clone Hero, YARG, Stage Tour & more.**

PanFestival turns Fortnite Festival Jam Tracks into ready-to-play song folders for the rhythm games you already use. Pick a library folder, tick which charts you want, click Convert. Songs already in your library are skipped, so just re-run it whenever new Jam Tracks drop.

<img src="panfestival_pf.png" width="150" alt="PanFestival icon">

## Screenshots

![PanFestival after a finished run](screenshots/main-finished.jpg)

*The full 804-song catalog, converted — live album art up top, everything you just grabbed in the Recently Downloaded rail.*

## Download

Grab the installer from the [latest release](../../releases/latest): run **`PanFestival-Setup.exe`** and it sets PanFestival up in `C:\Program Files (x86)\PanFestival` with a Start Menu shortcut and an uninstaller. Prefer portable? **`PanFestival.exe`** is still there too — a single self-contained file, no install, no Python, nothing else to set up.

**Auto-update:** starting with v1.0.1, PanFestival checks GitHub on launch and offers new versions right in the app. Installed copies update through the Setup; portable copies swap in the new EXE.

> **Windows SmartScreen:** the EXE isn't code-signed, so Windows may warn the first time you run it. Click **More info → Run anyway**. That's normal for small indie tools like this one.

## How it works

For every Jam Track, PanFestival builds a song folder with `song.ini`, `notes.mid`, album art, and five audio stems (drums, bass, guitar, vocals, backing) split from the track's master audio.

### Entry types

- **Pro** — the plastic-instrument charts (guitar / bass / drums / vocals). Filed directly in your library folder with plain `Artist - Title` folder names.
- **Tap** — the pad charts. Tick exactly one Tap part and its songs land in the library folder itself, tagged `(Tap)`. Tick two or more and each part gets its own folder beside the library, e.g. `Fortnite Festival - Tap Guitar`.

> **Tap parts are only playable in Stage Tour with STSuite.**

### STSuite

Tap charts need [STSuite](https://github.com/iamjrmh/STSuite), the free Stage Tour mod by JURMR. PanFestival has an **Install STSuite** button that downloads the official STSuite installer for you and launches it — it also sets up BepInEx and finds your game.

## Good to know

- **Brand-new songs:** if a Jam Track is too new for the community audio archive, PanFestival automatically falls back to the FNFestivaltoRB packages and splits the audio using the channel layout declared inside the package — so new songs usually convert with full audio right away. In the rare case one still lands chart-only, re-running PanFestival later fills the audio in automatically — nothing to redo by hand.
- **Re-running is safe.** Finished songs are skipped; if you tick new entry types later, PanFestival backfills just the missing entries for songs you already have.
- **What's inside the EXE:** PanFestival bundles `ffmpeg`; everything else — including the blurl audio decryption — is built into PanFestival itself, so it all works out of the box with no console windows popping up. The converter is based on the fest2ch pipeline; all charts are credited to Epic Games in each `song.ini`.
- **Windows Defender:** older builds bundled a third-party tool that Defender false-flagged as a virus (WinError 225). That tool is gone in v1.0.2 — the decryption is native now, so there's nothing to allow or exclude. (The EXE is still unsigned, so SmartScreen may still ask once on first run: **More info → Run anyway**.)

## Credits

- Charts: Epic Games (Fortnite Festival)
- [STSuite](https://github.com/iamjrmh/STSuite) by JURMR
- Audio archive: the Fortnite blurl community archive
- blurl format/decryption research: the blurlconvert project (its method is ported natively into PanFestival as of v1.0.2)
- Fallback audio packages: [FNFestivaltoRB](https://github.com/FEStoRB/FNFestivaltoRB) by FEStoRB

---

*Panhead Industries*
