#!/usr/bin/env python3
"""
PanFestival — Fortnite Festival song converter (WebView2 UI).
Converts Jam Tracks into song folders that play in Clone Hero, YARG,
Stage Tour and anywhere else that reads this format.

Same converter as the tkinter build (panfestival_lib.py); only the
shell changed: the window is a local HTML/CSS page rendered by
WebView2 (Microsoft Edge's engine, built into Windows 11) through
pywebview, so the styling is real CSS instead of tk widgets.

Tick the entries you want:
  * Pro entries — the plastic-instrument charts, filed in the library
    folder you pick (no label on the folder).
  * Tap entries — the pad charts. One selected Tap part shares the
    library folder (song folders tagged "(Tap)"); two or more each get
    their own folder beside the library, e.g.
    "Fortnite Festival - Tap Guitar". Tap parts are only playable in
    Stage Tour with STSuite.
Untick a whole group to skip it — e.g. Tap only, with no Pro entries.
Already-converted songs are skipped, so re-run this whenever new Jam
Tracks drop.

ffmpeg.exe and keys.bin are bundled inside the EXE (extracted to a
temp folder at launch) and run windowless — no PowerShell, no console
flashes. (blurl decryption is native since 1.0.2; the third-party
blurlconvert.exe tool is gone — Defender kept convicting it.)
"""

import base64
import io
import json
import os
import queue
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

import webview

# The app's own version. Bump this (and only this) for each release;
# the GitHub release tag (v1.0.2, ...) is compared against it at
# launch by the auto-updater below.
APP_VERSION = "1.0.7"
GITHUB_REPO = "panhead2016/PanFestival"


def _parse_version(tag: str):
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)", str(tag).strip())
    return tuple(int(x) for x in m.groups()) if m else None


def _pick_update(release, current: str, installed: bool = False):
    """(version, download URL) when a GitHub release dict offers a newer
    build than `current`, else None. Installed copies take the asset
    named PanFestival-Setup.exe; portable copies take any other
    PanFestival*.exe asset (PanFestival.exe, PanFestival.v1.0.4.exe, …)
    — a release carrying both can never feed the installer to a
    portable copy or the other way round. NOTE: the pickers shipped in
    1.0.2 and 1.0.3 matched the portable name EXACTLY (PanFestival.exe),
    so releases must keep that exact asset name until those builds are
    out of circulation."""
    remote = _parse_version(release.get("tag_name", ""))
    local = _parse_version(current)
    if remote is None or local is None or remote <= local:
        return None
    for asset in release.get("assets", []):
        name = str(asset.get("name", "")).lower()
        if installed:
            matched = name == "panfestival-setup.exe"
        else:
            matched = (name.startswith("panfestival")
                       and name.endswith(".exe")
                       and name != "panfestival-setup.exe")
        if matched:
            return (str(release.get("tag_name", "")).lstrip("v"),
                    asset.get("browser_download_url", ""))
    return None


def _is_installed() -> bool:
    """True when running from an Inno Setup install — its uninstaller
    (unins000.exe) sits beside the exe. False for the portable build
    and for dev runs."""
    if not getattr(sys, "frozen", False):
        return False
    try:
        return (Path(sys.executable).resolve().parent
                / "unins000.exe").exists()
    except Exception:
        return False

STSUITE_API = "https://api.github.com/repos/iamjrmh/STSuite/releases/latest"

HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<style>
  :root{
    --bg:#250F3F; --card1:#332353; --card2:#250F3F; --mutedbg:#512E72;
    --border:#512E72; --primary:#803795; --primary-hover:#BB75C9;
    --accent:#727CBB; --accent-hover:#B9AAD8; --accent-text:#140036;
    --violet:#803795; --flame:#BB75C9; --fg:#DDE3F2; --muted:#B9AAD8;
    --logbg:#140036; --logfg:#B9AAD8;
  }
  *{box-sizing:border-box; margin:0; padding:0; user-select:none;}
  html,body{height:100%;}
  body{
    font-family:"Segoe UI",system-ui,sans-serif; color:var(--fg);
    background:
      radial-gradient(900px 500px at 20% -10%, rgba(128,55,149,.38), transparent 60%),
      radial-gradient(620px 420px at 88% -8%, rgba(187,117,201,.16), transparent 60%),
      radial-gradient(820px 540px at 95% 112%, rgba(114,124,187,.20), transparent 60%),
      var(--bg);
    display:flex; flex-direction:column; overflow:hidden;
    padding:0 22px 10px; height:100vh;
  }
  .tb-btns{display:flex; gap:2px; flex:none; margin-left:4px;}
  .tb-btn{width:42px; height:28px; border-radius:7px; background:transparent;
    color:var(--muted); font-size:13px; line-height:1;}
  .tb-btn:hover{background:var(--mutedbg); color:var(--fg);}
  .tb-btn.close:hover{background:#E81123; color:#FFFFFF;}

  /* ---------- top bar ---------- */
  .topbar{display:flex; align-items:center; justify-content:space-between;
    gap:14px; padding:13px 0 4px; flex:none;}
  .wordmark{font-size:21px; font-weight:700; letter-spacing:.4px; white-space:nowrap;}
  .wordmark span{background:linear-gradient(90deg, var(--accent), var(--flame));
    -webkit-background-clip:text; background-clip:text; color:transparent;}
  .librow{display:flex; gap:8px; margin-top:12px; flex:none; align-items:center;}
  .liblabel{font-size:11px; font-weight:700; letter-spacing:.14em;
    color:var(--flame); flex:none;}
  input[type=text]{
    flex:1; background:var(--mutedbg); border:1px solid var(--border);
    border-radius:999px; color:var(--fg); font-size:13px; padding:8px 14px;
    outline:none; transition:border-color .15s, box-shadow .15s; min-width:0;
  }
  input[type=text]:focus{border-color:var(--accent);
    box-shadow:0 0 0 3px rgba(114,124,187,.25);}
  input[type=text]::placeholder{color:var(--muted);}
  button{font-family:inherit; cursor:pointer; border:none; border-radius:999px;
    transition:background .15s, transform .05s;}
  button:active{transform:translateY(1px);}
  button:disabled{cursor:default; opacity:.55; transform:none;}
  .btn-secondary{background:var(--primary); color:var(--fg);
    font-size:13px; padding:8px 15px; white-space:nowrap;}
  .btn-secondary:hover:not(:disabled){background:var(--primary-hover);}

  /* ---------- hero / now playing ---------- */
  .hero{flex:1; display:flex; flex-direction:column; align-items:center;
    justify-content:center; min-height:196px; padding:6px 0 2px;
    overflow:hidden;}
  .artwrap{position:relative; width:216px; height:216px;
    flex:none;}
  #np-art, .artph{
    position:absolute; inset:0; width:100%; height:100%; border-radius:18px;
    box-shadow:0 8px 22px rgba(0,0,0,.42), 0 2px 8px rgba(0,0,0,.35);
  }
  #np-art{object-fit:cover; opacity:0; transition:opacity .35s ease;}
  .artph{
    background:linear-gradient(140deg, #512E72, #332353 55%, #250F3F);
    border:1px solid var(--border);
    display:flex; align-items:center; justify-content:center;
    color:var(--accent); font-size:clamp(48px,10vh,120px); font-weight:200;
  }
  #np-state{margin-top:16px; font-size:clamp(10px,1.3vh,15px); font-weight:700;
    letter-spacing:2.6px; color:var(--flame); text-transform:uppercase;
    position:relative;}
  #np-title{margin-top:5px; font-size:clamp(20px,3.1vh,38px); font-weight:700; text-align:center;
    line-height:1.2; position:relative;
    max-width:92%; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;}
  #np-artist{margin-top:2px; font-size:clamp(13px,2vh,25px); color:var(--muted); text-align:center;
    position:relative;
    max-width:92%; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;}

  /* ---------- big progress ---------- */
  .progressblock{flex:none; padding:8px 2px 0;}
  #progress{height:16px; border-radius:8px; overflow:hidden;
    background:var(--mutedbg);
    box-shadow:inset 0 1px 4px rgba(0,0,0,.45);}
  #progress .bar{height:100%; width:0%; border-radius:8px; position:relative;
    overflow:hidden;
    background:linear-gradient(90deg, var(--flame), var(--violet), var(--accent));
    transition:width .5s ease;}
  #progress .bar::after{content:""; position:absolute; inset:0;
    background:linear-gradient(105deg, transparent 30%, rgba(255,255,255,.35) 50%, transparent 70%);
    background-size:220% 100%; animation:sheen 1.6s linear infinite;}
  @keyframes sheen{from{background-position:180% 0;} to{background-position:-80% 0;}}
  #progress.indet .bar{width:40%; transition:none;
    animation:slide 1.1s ease-in-out infinite alternate;}
  @keyframes slide{from{margin-left:0} to{margin-left:60%}}
  .progressmeta{display:flex; align-items:baseline; gap:12px; margin-top:7px; min-height:18px;}
  #status{color:var(--muted); font-size:12.5px; line-height:1.35; flex:1;
    white-space:nowrap; overflow:hidden; text-overflow:ellipsis;}
  #pct{color:var(--accent); font-size:13.5px; font-weight:700;
    font-variant-numeric:tabular-nums; white-space:nowrap;}

  /* ---------- controls ---------- */
  .controls{flex:none; margin-top:10px;
    background:linear-gradient(180deg, var(--card1), var(--card2));
    border:1px solid var(--border); border-radius:16px;
    padding:11px 14px 12px; box-shadow:0 8px 24px rgba(0,0,0,.35);}
  .chiprow{display:flex; align-items:center; gap:7px; flex-wrap:wrap;}
  .chipgroup{display:flex; align-items:center; gap:7px; flex-wrap:wrap;}
  .chiprow + .chiprow{margin-top:9px;}
  .grouplabel{font-size:12px; font-weight:700; letter-spacing:1.4px;
    color:var(--accent); width:38px; flex:none;}
  .chiprow.tap .grouplabel{color:var(--flame);}
  .chip input{position:absolute; opacity:0; width:0; height:0;}
  .chip span{display:inline-block; padding:6px 13px; border-radius:999px;
    border:1px solid var(--border); background:rgba(20,0,54,.4);
    color:var(--muted); font-size:13px; cursor:pointer; transition:all .15s;
    opacity:.55;}
  .chip span:hover{color:var(--fg); opacity:.8;}
  .chip input:checked + span{background:var(--accent); border-color:var(--accent);
    color:var(--accent-text); font-weight:700; opacity:1;
    box-shadow:0 0 0 1px var(--accent), 0 3px 12px rgba(114,124,187,.55);}
  .chip input:checked + span::before{content:"✓ ";}
  .chiprow.tap .chip input:checked + span{background:var(--flame);
    border-color:var(--flame); color:#FFFFFF;
    box-shadow:0 0 0 1px var(--flame), 0 3px 12px rgba(187,117,201,.55);}
  .groupctl{display:flex; gap:4px; margin-left:4px;}
  .mini-btn{background:transparent; border:1px solid var(--border);
    color:var(--muted); font-size:11px; font-weight:600; padding:4px 11px;
    border-radius:999px;}
  .mini-btn:hover{color:var(--fg); border-color:var(--accent);}
  .tapnote{color:var(--muted); font-size:11px; margin-left:2px;}
  #stsuite{margin-left:auto;}
  .convertrow{flex:none; margin-top:11px; display:flex; gap:10px;}
  .btn-pick{background:var(--primary); color:var(--fg); font-size:14.5px;
    font-weight:600; padding:14px 18px; border-radius:14px; white-space:nowrap;}
  .btn-pick:hover:not(:disabled){background:var(--primary-hover);}
  .btn-danger{background:#B02A4A; color:#FFFFFF; font-size:14.5px;
    font-weight:700; padding:14px 20px; border-radius:14px; white-space:nowrap;}
  .btn-danger:hover:not(:disabled){background:#C9355C;}
  #convert{
    flex:1; padding:clamp(12px,1.8vh,22px) 0; font-size:clamp(15px,2vh,24px); font-weight:700;
    background:linear-gradient(90deg, var(--flame), var(--violet), var(--accent));
    color:#FFFFFF; text-shadow:0 1px 3px rgba(10,0,40,.45); border-radius:14px;
    box-shadow:0 6px 22px rgba(128,55,149,.45);
  }
  #convert:hover:not(:disabled){filter:brightness(1.12);}

  /* ---------- layout + recently downloaded rail ---------- */
  .layout{display:flex; gap:16px; flex:1; min-height:0; margin-top:12px;}
  .main{flex:1; display:flex; flex-direction:column; min-width:0;}
  .rail{width:clamp(240px,19vw,400px); flex:none; display:flex; flex-direction:column;
    background:linear-gradient(180deg, var(--card1), var(--card2));
    border:1px solid var(--border); border-radius:16px; padding:12px;}
  .rail-head{font-size:11px; font-weight:700; letter-spacing:2.2px;
    text-transform:uppercase; color:var(--flame); flex:none; margin-bottom:10px;}
  #recent-list{flex:1; overflow-y:auto; min-height:0; display:flex;
    flex-direction:column; gap:6px;}
  #recent-list::-webkit-scrollbar{width:9px;}
  #recent-list::-webkit-scrollbar-thumb{background:#512E72; border-radius:5px;}
  .recent-row{display:flex; align-items:center; gap:10px; padding:6px;
    border-radius:10px; background:rgba(11,5,24,.35); flex:none;}
  .recent-row.clickable{cursor:pointer;}
  .recent-row.clickable:hover{background:rgba(81,46,114,.55);}
  .recent-note{font-size:11px; color:var(--flame); margin-top:1px;
    white-space:nowrap; overflow:hidden; text-overflow:ellipsis;}
  .recent-row.was-skipped .recent-art{opacity:.65;}
  .recent-art{width:clamp(40px,4.6vh,64px); height:clamp(40px,4.6vh,64px); border-radius:8px; object-fit:cover;
    flex:none; opacity:0; transition:opacity .3s; background:var(--mutedbg);}
  .recent-meta{min-width:0;}
  .recent-title{font-size:clamp(12.5px,1.5vh,17px); font-weight:600; white-space:nowrap;
    overflow:hidden; text-overflow:ellipsis;}
  .recent-artist{font-size:clamp(11.5px,1.35vh,15px); color:var(--muted); white-space:nowrap;
    overflow:hidden; text-overflow:ellipsis;}
  .recent-empty{color:var(--muted); font-size:12.5px; line-height:1.5;
    padding:6px 2px;}

  /* ---------- song picker ---------- */
  /* ---------- boot splash ---------- */
  #splash{position:fixed; inset:0; z-index:9500; display:flex;
    flex-direction:column; align-items:center; justify-content:center;
    background:
      radial-gradient(900px 500px at 20% -10%, rgba(128,55,149,.38), transparent 60%),
      radial-gradient(820px 540px at 95% 112%, rgba(114,124,187,.20), transparent 60%),
      var(--bg);
    transition:opacity .45s ease;}
  #splash.done{opacity:0; pointer-events:none;}
  .splash-name{font-size:clamp(46px,9vh,92px); font-weight:800;
    letter-spacing:.4px; color:var(--fg);
    text-shadow:0 10px 34px rgba(0,0,0,.45);}
  .splash-name span{background:linear-gradient(90deg, var(--flame), var(--violet), var(--accent));
    -webkit-background-clip:text; background-clip:text; color:transparent;}
  .splash-bar{margin-top:30px; width:min(430px,62vw); height:10px;
    background:var(--logbg); border:1px solid var(--border); border-radius:6px;
    overflow:hidden;}
  .splash-fill{height:100%; width:0%; border-radius:6px;
    background:linear-gradient(90deg, var(--flame), var(--violet), var(--accent));
    animation:splashload 1.5s ease-out forwards; transition:width .25s ease;}
  @keyframes splashload{from{width:0%;} to{width:88%;}}
  #splash.full .splash-fill{animation:none; width:100%;}
  .splash-status{margin-top:12px; font-size:13px; color:var(--muted);
    letter-spacing:1.6px; text-transform:uppercase;}
  .splash-brand{position:absolute; bottom:26px; font-size:12.5px;
    color:var(--muted); letter-spacing:2.2px; text-transform:uppercase;}

  /* ---------- resize grips (frameless window) ---------- */
  .grip{position:fixed; z-index:9000;}
  .grip.n{top:0; left:14px; right:14px; height:6px; cursor:ns-resize;}
  .grip.s{bottom:0; left:14px; right:14px; height:6px; cursor:ns-resize;}
  .grip.w{left:0; top:14px; bottom:14px; width:6px; cursor:ew-resize;}
  .grip.e{right:0; top:14px; bottom:14px; width:6px; cursor:ew-resize;}
  .grip.nw{top:0; left:0; width:14px; height:14px; cursor:nwse-resize;}
  .grip.ne{top:0; right:0; width:14px; height:14px; cursor:nesw-resize;}
  .grip.sw{bottom:0; left:0; width:14px; height:14px; cursor:nesw-resize;}
  .grip.se{bottom:0; right:0; width:14px; height:14px; cursor:nwse-resize;}

  #picker{position:fixed; inset:0; z-index:50; display:flex;
    align-items:center; justify-content:center;
    background:rgba(8,3,18,.74);}
  #picker.hidden{display:none;}
  .picker-card{width:min(680px,94vw); height:min(660px,92vh);
    display:flex; flex-direction:column;
    background:linear-gradient(180deg, var(--card1), var(--card2));
    border:1px solid var(--border); border-radius:18px;
    box-shadow:0 24px 60px rgba(0,0,0,.6); padding:16px 18px;}
  #updater{position:fixed; inset:0; z-index:60; display:flex;
    align-items:center; justify-content:center;
    background:rgba(8,3,18,.74);}
  #updater.hidden{display:none;}
  #tapask{position:fixed; inset:0; z-index:60; display:flex;
    align-items:center; justify-content:center;
    background:rgba(8,3,18,.74);}
  #tapask.hidden{display:none;}
  .tapask-remember{display:flex; gap:8px; align-items:center;
    justify-content:center; margin-top:16px; color:var(--muted);
    font-size:13px; cursor:pointer;}
  #settings{position:fixed; inset:0; z-index:55; display:flex;
    align-items:center; justify-content:center;
    background:rgba(8,3,18,.74);}
  #settings.hidden{display:none;}
  .update-card.settings-card{width:min(540px,94vw); text-align:left;}
  .set-tabs{display:flex; gap:8px; align-items:center; margin-bottom:16px;}
  .set-tab{padding:8px 16px; border-radius:99px; cursor:pointer;
    border:1px solid var(--border); background:transparent;
    color:var(--muted); font-size:14px; font-weight:600;}
  .set-tab.active{color:var(--fg); background:var(--mutedbg);
    border-color:var(--violet);}
  .set-x{margin-left:auto;}
  #pane-settings.hidden{display:none;}
  #pane-about.hidden{display:none;}
  #pane-about{text-align:center;}
  .set-row{display:flex; gap:18px; align-items:center;
    justify-content:space-between;}
  .set-info{flex:1; min-width:0;}
  .set-name{font-weight:700; font-size:15px;}
  .set-desc{color:var(--muted); font-size:13px; margin-top:4px;
    line-height:1.45;}
  .set-choices{display:flex; gap:8px; margin-top:12px; flex-wrap:wrap;}
  .set-choice{background:transparent; border:1px solid var(--border);
    color:var(--muted); border-radius:999px; padding:7px 14px;
    font-size:13px; cursor:pointer;}
  .set-choice.active{background:var(--primary); border-color:var(--primary);
    color:#fff; font-weight:700;}
  .set-choice.active::before{content:"\2713  ";}
  .about-badge{display:block; width:168px; height:168px; margin:0 auto 12px;}
  .about-brand{font-size:28px; text-align:center;}
  .about-blurb{margin-top:14px; line-height:1.55;}
  #upd-status{min-height:20px; margin-top:10px;}
  .update-card{width:min(440px,92vw);
    background:linear-gradient(180deg, var(--card1), var(--card2));
    border:1px solid var(--border); border-radius:18px;
    box-shadow:0 24px 60px rgba(0,0,0,.6); padding:22px 24px; text-align:center;}
  .update-title{font-size:19px; font-weight:700;}
  .update-text{margin-top:8px; color:var(--muted); font-size:14px; line-height:1.45;}
  .update-btns{display:flex; gap:10px; justify-content:center; margin-top:18px;}
  .update-btn{padding:10px 18px; border-radius:12px; cursor:pointer;
    border:1px solid var(--border); background:var(--mutedbg);
    color:var(--fg); font-size:14px; font-weight:600;}
  .update-btn.primary{border:none; color:#fff;
    background:linear-gradient(90deg, var(--flame), var(--violet), var(--accent));}
  .update-bar{height:8px; border-radius:99px; background:var(--mutedbg);
    overflow:hidden; margin-top:16px; display:none;}
  .update-bar > div{height:100%; width:0%; border-radius:99px;
    background:linear-gradient(90deg, var(--flame), var(--violet), var(--accent));
    transition:width .2s ease;}
  .picker-head{display:flex; align-items:center; gap:10px; flex:none;}
  .picker-title{font-size:17px; font-weight:700; white-space:nowrap;}
  .picker-head input{flex:1;}
  .picker-tools{display:flex; align-items:center; gap:8px;
    margin-top:12px; flex:none;}
  #pick-count{color:var(--muted); font-size:12.5px; margin-left:auto;}
  #pick-list{flex:1; overflow-y:auto; margin-top:10px; min-height:0;
    border:1px solid var(--border); border-radius:12px;
    background:rgba(11,5,24,.45); padding:6px;}
  #pick-list::-webkit-scrollbar{width:9px;}
  #pick-list::-webkit-scrollbar-thumb{background:#512E72; border-radius:5px;}
  .pick-row{display:flex; align-items:center; gap:10px; padding:6px 9px;
    border-radius:8px; cursor:pointer; font-size:13.5px;}
  .pick-row:hover{background:var(--mutedbg);}
  .pick-row input{width:16px; height:16px; accent-color:var(--violet); flex:none;}
  .pick-row .t{font-weight:600;}
  .pick-row .a{color:var(--muted);}
  .pick-row .y{color:var(--muted); margin-left:auto; font-size:12px; flex:none;}
  #pick-sort{background:var(--mutedbg); color:var(--fg);
    border:1px solid var(--border); border-radius:10px;
    font-size:12.5px; padding:7px 9px; cursor:pointer;}
  .pick-loading{color:var(--muted); padding:18px; text-align:center; font-size:13.5px;}
  .picker-foot{flex:none; margin-top:12px;}
  #pick-error{color:#FF7D9C; font-size:13px; min-height:18px;
    margin-bottom:8px; text-align:center;}
  #pick-go{width:100%; padding:13px 0; font-size:15.5px; font-weight:700;
    background:linear-gradient(90deg, var(--flame), var(--violet), var(--accent));
    color:#FFFFFF; text-shadow:0 1px 3px rgba(10,0,40,.45); border-radius:12px;
    box-shadow:0 6px 22px rgba(128,55,149,.45);}
  #pick-go:hover:not(:disabled){filter:brightness(1.12);}

  /* ---------- log strip ---------- */
  .logrow{flex:none; margin-top:9px; display:flex;}
  #logtoggle{background:transparent; color:var(--muted); font-size:12.5px;
    padding:4px 9px; border-radius:8px; display:flex; gap:7px; align-items:center;}
  #logtoggle:hover{background:var(--mutedbg); color:var(--fg);}
  #logtoggle .prompt{font-family:Consolas,"Cascadia Mono",monospace;
    color:var(--accent); font-weight:700; font-size:13px;}
  #logcaret{font-size:10px;}
  #log{display:none;}
  #log.open{display:block;}
  #log{
    flex:0 1 auto; min-height:64px; margin-top:8px; background:var(--logbg); color:var(--logfg);
    border:1px solid var(--border); border-radius:12px;
    font-family:Consolas,"Cascadia Mono",monospace; font-size:11.5px;
    line-height:1.5; padding:8px 12px; height:min(248px,32vh); overflow-y:auto;
    white-space:pre-wrap; word-break:break-word; user-select:text;
    box-shadow:inset 0 2px 10px rgba(0,0,0,.5);
  }
  #log::-webkit-scrollbar{width:9px;}
  #log::-webkit-scrollbar-thumb{background:#512E72; border-radius:5px;}

</style>
</head>
<body>
  <div id="splash">
    <div class="splash-name">Pan<span>Festival</span></div>
    <div class="splash-bar"><div class="splash-fill"></div></div>
    <div class="splash-status">Starting up…</div>
    <div class="splash-brand">Panhead Industries</div>
  </div>

  <div class="grip n" data-dir="3"></div>
  <div class="grip s" data-dir="6"></div>
  <div class="grip w" data-dir="1"></div>
  <div class="grip e" data-dir="2"></div>
  <div class="grip nw" data-dir="4"></div>
  <div class="grip ne" data-dir="5"></div>
  <div class="grip sw" data-dir="7"></div>
  <div class="grip se" data-dir="8"></div>



  <div class="topbar pywebview-drag-region">
    <div class="wordmark">Pan<span>Festival</span></div>
    <div class="tb-btns">
      <button class="tb-btn" id="set-open" title="Settings & About">&#x2699;</button>
      <button class="tb-btn" id="win-min" title="Minimize">&#8212;</button>
      <button class="tb-btn" id="win-max" title="Maximize">&#x25A2;</button>
      <button class="tb-btn close" id="win-close" title="Close">&#x2715;</button>
    </div>
  </div>

  <div class="layout">
  <div class="main">
  <div class="hero">
    <div class="artwrap">
      <div class="artph">♪</div>
      <img id="np-art" alt="">
    </div>
    <div id="np-state">Ready</div>
    <div id="np-title">Your library, converted</div>
    <div id="np-artist">Pick a folder, tick your parts, hit Convert</div>
  </div>

  <div class="progressblock">
    <div id="progress"><div class="bar"></div></div>
    <div class="progressmeta">
      <div id="status">Ready — songs already in the library are skipped.</div>
      <div id="pct"></div>
    </div>
  </div>

  <div class="controls">
    <div class="chiprow pro">
      <div class="grouplabel">PRO</div>
      <div id="pro-parts" class="chipgroup"></div>
      <div class="groupctl">
        <button class="mini-btn" id="pro-all">All</button>
        <button class="mini-btn" id="pro-none">None</button>
      </div>
    </div>
    <div class="chiprow tap">
      <div class="grouplabel">TAP</div>
      <div id="tap-parts" class="chipgroup"></div>
      <div class="groupctl">
        <button class="mini-btn" id="tap-all">All</button>
        <button class="mini-btn" id="tap-none">None</button>
      </div>
      <span class="tapnote">Tap parts play in Stage Tour with STSuite.</span>
      <button class="btn-secondary" id="stsuite">Install STSuite</button>
    </div>
  </div>

  <div class="librow">
    <span class="liblabel">OUTPUT FOLDER</span>
    <input type="text" id="out">
    <button class="btn-secondary" id="browse">Browse…</button>
  </div>

  <div class="convertrow">
    <button id="convert">Convert / Update Library</button>
    <button id="pick" class="btn-pick">Pick songs…</button>
    <button id="cancel" class="btn-danger" disabled>Cancel</button>
  </div>

  <div class="logrow">
    <button id="logtoggle"><span class="prompt">&gt;_</span> Log <span id="logcaret">&#9656;</span></button>
  </div>
  <div id="log"></div>
  </div>
  <aside class="rail">
    <div class="rail-head">Recently downloaded</div>
    <div id="recent-list">
      <div class="recent-empty">Songs you convert will land here, newest first — art, title and artist for each one.</div>
    </div>
  </aside>
  </div>


  <div id="updater" class="hidden">
    <div class="update-card">
      <div class="update-title">Update available</div>
      <div class="update-text" id="update-text">A new version of PanFestival is ready.</div>
      <div class="update-bar" id="update-bar"><div></div></div>
      <div class="update-btns" id="update-btns">
        <button class="update-btn primary" id="update-yes">Update now</button>
        <button class="update-btn" id="update-no">Later</button>
      </div>
    </div>
  </div>

  <div id="tapask" class="hidden">
    <div class="update-card">
      <div class="update-title">Where should the Tap folders go?</div>
      <div class="update-text">You picked more than one Tap part, so each part gets its own folder — <b>Fortnite Festival - Tap Guitar</b>, <b>Fortnite Festival - Tap Bass</b>, and so on. Put them inside your output folder, or beside it in the parent folder?</div>
      <div class="update-btns">
        <button class="update-btn primary" id="tapask-inside">Inside the output folder</button>
        <button class="update-btn" id="tapask-parent">Beside it (parent folder)</button>
      </div>
      <label class="tapask-remember" id="tapask-remember-row"><input type="checkbox" id="tapask-remember"> Remember my choice</label>
      <div class="update-btns">
        <button class="update-btn" id="tapask-cancel">Cancel</button>
      </div>
    </div>
  </div>

  <div id="settings" class="hidden">
    <div class="update-card settings-card">
      <div class="set-tabs">
        <button class="set-tab active" id="tab-settings">Settings</button>
        <button class="set-tab" id="tab-about">About</button>
        <button class="tb-btn close set-x" id="set-close" title="Close">&#x2715;</button>
      </div>
      <div id="pane-settings">
        <div class="set-row">
          <div class="set-info">
            <div class="set-name">Tap folders</div>
            <div class="set-desc">When a conversion uses two or more Tap parts, each part gets its own folder. Choose where those folders are created — or be asked every time.</div>
            <div class="set-choices">
              <button class="set-choice" data-layout="inside">Inside output folder</button>
              <button class="set-choice" data-layout="parent">Parent folder</button>
              <button class="set-choice" data-layout="">Ask each time</button>
            </div>
          </div>
        </div>
      </div>
      <div id="pane-about" class="hidden">
        <img class="about-badge" alt="Panhead Industries" src="data:image/png;base64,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">
        <div class="wordmark about-brand">Pan<span>Festival</span></div>
        <div class="update-text">Version <span id="about-ver"></span> · Panhead Industries</div>
        <div class="update-text about-blurb">Turns Fortnite Festival Jam Tracks into ready-to-play songs for Clone Hero, YARG and Stage Tour — charts, stems, artwork and all.<br><br>Forged by one guy, out of love, spite, and an almost unreasonable attention to folder names.</div>
        <div class="update-btns">
          <button class="update-btn primary" id="upd-check">Check for updates</button>
        </div>
        <div class="update-text" id="upd-status"></div>
      </div>
    </div>
  </div>

  <div id="picker" class="hidden">
    <div class="picker-card">
      <div class="picker-head">
        <div class="picker-title">Pick songs</div>
        <input type="text" id="pick-search" placeholder="Search artist or title…">
        <button class="tb-btn close" id="pick-close" title="Close">&#x2715;</button>
      </div>
      <div class="picker-tools">
        <button class="btn-secondary" id="pick-all">Select all</button>
        <button class="btn-secondary" id="pick-none">Select none</button>
        <select id="pick-sort" title="Sort the list">
          <option value="title">Sort: Title A–Z</option>
          <option value="artist" selected>Sort: Artist A–Z</option>
          <option value="year-desc">Sort: Newest year</option>
          <option value="year-asc">Sort: Oldest year</option>
        </select>
        <span id="pick-count"></span>
      </div>
      <div id="pick-list"><div class="pick-loading">Loading the Festival catalog…</div></div>
      <div class="picker-foot">
        <div id="pick-error"></div>
        <button id="pick-go">Convert selected</button>
      </div>
    </div>
  </div>

<script>
  const PARTS = ["guitar","bass","drums","vocals"];
  function buildParts(elId, prefix, defaultsOn){
    const el = document.getElementById(elId);
    PARTS.forEach(p => {
      const label = document.createElement("label");
      label.className = "chip";
      label.innerHTML = `<input type="checkbox" id="${prefix.toLowerCase()}-${p}" ${defaultsOn?"checked":""}>
        <span>${prefix} ${p[0].toUpperCase()+p.slice(1)}</span>`;
      el.appendChild(label);
    });
  }
  buildParts("pro-parts","Pro",true);
  buildParts("tap-parts","Tap",false);

  function setGroup(prefix, on){
    PARTS.forEach(p => { document.getElementById(prefix + "-" + p).checked = on; });
  }
  document.getElementById("update-yes").addEventListener("click", () => {
    try { pywebview.api.update_accept(); } catch (e) {}
  });
  document.getElementById("update-no").addEventListener("click", () => {
    document.getElementById("updater").classList.add("hidden");
    try { pywebview.api.update_dismiss(); } catch (e) {}
  });
  document.getElementById("pro-all").addEventListener("click", () => setGroup("pro", true));
  document.getElementById("pro-none").addEventListener("click", () => setGroup("pro", false));
  document.getElementById("tap-all").addEventListener("click", () => setGroup("tap", true));
  document.getElementById("tap-none").addEventListener("click", () => setGroup("tap", false));

  // boot splash: hold ~1s, finish the bar when the API is live, fade out
  (function(){
    const sp = document.getElementById("splash");
    let dismissed = false;
    function dismiss(){
      if (dismissed || !sp) return;
      dismissed = true;
      sp.classList.add("full");
      setTimeout(() => { sp.classList.add("done");
        setTimeout(() => sp.remove(), 550); }, 320);
    }
    window.addEventListener("pywebviewready", () => setTimeout(dismiss, 1000));
    setTimeout(dismiss, 4500);  // safety net
  })();

  // album art sizing: measure the hero's real leftover space and fit
  // the art into it (JS-measured, so log toggles and window drags can
  // never make it overlap the controls again)
  function fitArt(){
    const hero = document.querySelector(".hero");
    const art = document.querySelector(".artwrap");
    if (!hero || !art) return;
    const availH = hero.clientHeight - 118;  // state + title + artist
    const availW = hero.clientWidth * 0.92;
    const size = Math.max(84, Math.min(480, availH, availW));
    art.style.width = size + "px";
    art.style.height = size + "px";
  }
  window.addEventListener("resize", fitArt);
  if (window.ResizeObserver)
    new ResizeObserver(fitArt).observe(document.querySelector(".hero"));
  fitArt();

  // frameless resize grips -> manual drag-resize through the API
  // (the OS sizing loop ignores borderless windows, so the page tracks
  // the pointer itself and moves/resizes the window to match)
  document.querySelectorAll(".grip").forEach(g => {
    g.addEventListener("mousedown", async e => {
      e.preventDefault();
      const code = parseInt(g.dataset.dir, 10);
      const west = [1, 4, 7].includes(code), east = [2, 5, 8].includes(code);
      const north = [3, 4, 5].includes(code), south = [6, 7, 8].includes(code);
      let geo;
      try { geo = await pywebview.api.get_geometry(); } catch (err) { return; }
      if (!geo) return;
      const sx = e.screenX, sy = e.screenY;
      const gx = geo.x, gy = geo.y, gw = geo.width, gh = geo.height;
      let queued = null, applying = false;
      const apply = async () => {
        if (applying || !queued) return;
        applying = true;
        const r = queued; queued = null;
        try { await pywebview.api.set_geometry(r[0], r[1], r[2], r[3]); } catch (err) {}
        applying = false;
        if (queued) apply();
      };
      const onMove = ev => {
        const dx = ev.screenX - sx, dy = ev.screenY - sy;
        let x = gx, y = gy, w = gw, h = gh;
        if (east) w = gw + dx;
        if (west) { x = gx + dx; w = gw - dx; }
        if (south) h = gh + dy;
        if (north) { y = gy + dy; h = gh - dy; }
        if (w < 1020) { if (west) x = gx + (gw - 1020); w = 1020; }
        if (h < 700) { if (north) y = gy + (gh - 700); h = 700; }
        queued = [Math.round(x), Math.round(y), Math.round(w), Math.round(h)];
        apply();
      };
      const onUp = () => {
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    });
  });

  const logEl = document.getElementById("log");
  document.getElementById("logtoggle").addEventListener("click", () => {
    const open = logEl.classList.toggle("open");
    document.getElementById("logcaret").textContent = open ? "▾" : "▸";
    if (open) logEl.scrollTop = logEl.scrollHeight;
    try { pywebview.api.set_log_open(open); } catch (e) {}
  });
  function pfLog(line){
    logEl.textContent += line + "\n";
    logEl.scrollTop = logEl.scrollHeight;
  }
  function pfStatus(text){ document.getElementById("status").textContent = text; }

  const artImg = document.getElementById("np-art");
  artImg.addEventListener("load", () => { artImg.style.opacity = "1"; });
  artImg.addEventListener("error", () => { artImg.style.opacity = "0"; });
  let npSeq = 0;
  function pfSong(artist, title, seq){
    npSeq = seq;
    document.getElementById("np-title").textContent = title || "Unknown title";
    document.getElementById("np-artist").textContent = artist || "";
    document.getElementById("np-state").textContent = "Now converting";
    artImg.style.opacity = "0";
    artImg.removeAttribute("src");
  }
  function pfArt(seq, dataUri){
    if (seq !== npSeq) return;  // a newer song already took over
    artImg.src = dataUri;
  }
  function pfSkipShow(artist, title, seq, kind){
    npSeq = seq;
    document.getElementById("np-title").textContent = title || "Unknown title";
    document.getElementById("np-artist").textContent = artist || "";
    document.getElementById("np-state").textContent =
      kind === "refreshed" ? "Refreshed — parts updated" : "Skipped — already downloaded";
    artImg.style.opacity = "0";
    artImg.removeAttribute("src");
  }
  function pfRecent(artist, title, seq, folder, kind){
    const list = document.getElementById("recent-list");
    const empty = list.querySelector(".recent-empty");
    if (empty) empty.remove();
    const row = document.createElement("div");
    row.className = "recent-row"; row.dataset.seq = seq;
    if (folder){
      row.classList.add("clickable");
      row.title = "Open this song's folder";
      row.addEventListener("click", () => {
        try { pywebview.api.open_folder(folder); } catch (e) {}
      });
    }
    const img = document.createElement("img");
    img.className = "recent-art"; img.alt = "";
    const meta = document.createElement("div"); meta.className = "recent-meta";
    const t = document.createElement("div");
    t.className = "recent-title"; t.textContent = title || "Unknown title";
    const a = document.createElement("div");
    a.className = "recent-artist"; a.textContent = artist || "";
    meta.append(t, a);
    if (kind){
      const n = document.createElement("div");
      n.className = "recent-note";
      n.textContent = kind === "refreshed" ? "Refreshed — parts updated"
                                           : "Skipped — already downloaded";
      meta.append(n);
      row.classList.add("was-skipped");
    }
    row.append(img, meta);
    list.prepend(row);
    while (list.children.length > 24) list.lastElementChild.remove();
  }
  function pfRecentArt(seq, dataUri){
    const row = document.querySelector('.recent-row[data-seq="' + seq + '"]');
    if (!row) return;
    const img = row.querySelector(".recent-art");
    img.addEventListener("load", () => { img.style.opacity = "1"; }, {once:true});
    img.src = dataUri;
  }

  function pfVersion(v){
    const el = document.getElementById("about-ver");
    if (el) el.textContent = "v" + v;
  }
  function pfUpdatePrompt(version){
    document.getElementById("update-text").textContent =
      "PanFestival " + version + " is available. Update now? It will download and take care of the rest.";
    document.getElementById("updater").classList.remove("hidden");
  }
  function pfUpdateProgress(pct){
    const bar = document.getElementById("update-bar");
    bar.style.display = "block";
    bar.querySelector("div").style.width = pct + "%";
    document.getElementById("update-text").textContent =
      pct >= 100 ? "Installing — restarting…" : "Downloading update… " + pct + "%";
    if (pct > 0) document.getElementById("update-btns").style.display = "none";
  }
  function pfUpdateFailed(){
    document.getElementById("update-text").textContent =
      "The update couldn't be downloaded. You're still on this version — it'll offer again next launch.";
    document.getElementById("update-bar").style.display = "none";
    const btns = document.getElementById("update-btns");
    btns.style.display = "flex";
    document.getElementById("update-yes").style.display = "none";
    document.getElementById("update-no").textContent = "OK";
  }

  let converting = false;
  function pfBusy(busy){
    converting = busy;
    document.getElementById("convert").disabled = busy;
    document.getElementById("cancel").disabled = !busy;
    const bar = document.getElementById("progress");
    if (busy){
      bar.className = "on";
      bar.querySelector(".bar").style.width = "0%";
      document.getElementById("np-state").textContent = "Starting…";
    } else {
      bar.className = "";
      document.getElementById("pct").textContent = "";
      document.getElementById("np-state").textContent = "Finished";
    }
  }
  function pfProgress(pct, done, total){
    const bar = document.getElementById("progress");
    bar.className = "on";
    bar.querySelector(".bar").style.width = pct + "%";
    document.getElementById("pct").textContent =
      pct + "% · " + done + " / " + total;
  }
  function pfDownloadProgress(pct){
    const bar = document.getElementById("progress");
    bar.className = "on";
    bar.querySelector(".bar").style.width = pct + "%";
    document.getElementById("pct").textContent = pct + "%";
  }
  function pfInstallBusy(busy){
    document.getElementById("stsuite").disabled = busy;
    const bar = document.getElementById("progress");
    if (busy){
      bar.className = "on indet";
      document.getElementById("np-state").textContent = "Installing STSuite";
    } else if (!converting) {
      bar.className = "";
      document.getElementById("pct").textContent = "";
    }
  }
  function pfSetOut(path){ if(path) document.getElementById("out").value = path; }

  function partsArg(prefix){
    const chosen = PARTS.filter(p => document.getElementById(prefix+"-"+p).checked);
    return chosen.length ? chosen.join(",") : "none";
  }

  document.getElementById("browse").addEventListener("click", async () => {
    const path = await window.pywebview.api.browse();
    if (path) document.getElementById("out").value = path;
  });
  // Tap-folder placement: with 2+ Tap parts ticked, each part gets its
  // own "Fortnite Festival - Tap <Part>" folder. Ask where they go —
  // inside the output folder or beside it — unless a choice was
  // remembered. Resolves "inside" / "parent", or null on Cancel.
  let tapAskResolve = null;
  async function pfTapState(known){
    let saved = known;
    if (saved === undefined){
      saved = "";
      try{ saved = await window.pywebview.api.get_tap_layout(); }catch(e){}
    }
    document.querySelectorAll(".set-choice").forEach(b =>
      b.classList.toggle("active", (b.dataset.layout || "") === (saved || "")));
  }
  document.querySelectorAll(".set-choice").forEach(b =>
    b.addEventListener("click", async () => {
      const v = b.dataset.layout || "";
      try{ await window.pywebview.api.set_tap_layout(v); }catch(e){}
      pfTapState(v);
    }));
  function tapAskShow(){
    document.getElementById("tapask").classList.remove("hidden");
  }
  async function tapAskDone(choice){
    document.getElementById("tapask").classList.add("hidden");
    if (choice && document.getElementById("tapask-remember").checked){
      try{ await window.pywebview.api.set_tap_layout(choice); }catch(e){}
      pfTapState(choice);
    }
    if (tapAskResolve){ const r = tapAskResolve; tapAskResolve = null; r(choice); }
  }
  document.getElementById("tapask-inside").addEventListener("click", () => tapAskDone("inside"));
  document.getElementById("tapask-parent").addEventListener("click", () => tapAskDone("parent"));
  document.getElementById("tapask-cancel").addEventListener("click", () => tapAskDone(null));
  async function tapLayout(){
    const n = PARTS.filter(p => document.getElementById("tap-"+p).checked).length;
    if (n < 2) return "inside";
    let saved = "";
    try{ saved = await window.pywebview.api.get_tap_layout(); }catch(e){}
    if (saved === "inside" || saved === "parent") return saved;
    document.getElementById("tapask-remember").checked = false;
    tapAskShow();
    return await new Promise(res => { tapAskResolve = res; });
  }
  pfTapState();

  // Settings & About dialog (gear in the title bar). The brand/version
  // line and the Tap-folders setting live here now, not in a footer.
  function setTab(name){
    document.getElementById("tab-settings").classList.toggle("active", name === "settings");
    document.getElementById("tab-about").classList.toggle("active", name === "about");
    document.getElementById("pane-settings").classList.toggle("hidden", name !== "settings");
    document.getElementById("pane-about").classList.toggle("hidden", name !== "about");
  }
  document.getElementById("set-open").addEventListener("click", () => {
    setTab("settings");
    pfTapState();
    document.getElementById("settings").classList.remove("hidden");
  });
  document.getElementById("set-close").addEventListener("click", () => {
    document.getElementById("settings").classList.add("hidden");
  });
  document.getElementById("tab-settings").addEventListener("click", () => setTab("settings"));
  document.getElementById("tab-about").addEventListener("click", () => setTab("about"));
  document.getElementById("upd-check").addEventListener("click", async () => {
    const btn = document.getElementById("upd-check");
    const st = document.getElementById("upd-status");
    btn.disabled = true;
    st.textContent = "Checking for updates…";
    let res = "error";
    try{ res = await window.pywebview.api.check_update_now(); }catch(e){}
    btn.disabled = false;
    if (res === "update"){
      st.textContent = "";
      document.getElementById("settings").classList.add("hidden");
    } else if (res === "current"){
      st.textContent = "You're up to date — this is the latest version.";
    } else {
      st.textContent = "Couldn't reach GitHub just now. Try again in a bit.";
    }
  });

  document.getElementById("convert").addEventListener("click", async () => {
    const out = document.getElementById("out").value.trim();
    const layout = await tapLayout();
    if (!layout) return;
    const err = await window.pywebview.api.start_convert(out, partsArg("pro"), partsArg("tap"), layout);
    if (err) pfStatus(err);
  });
  document.getElementById("stsuite").addEventListener("click", () => {
    window.pywebview.api.install_stsuite();
  });
  document.getElementById("win-min").addEventListener("click", () => {
    window.pywebview.api.win_minimize();
  });
  document.getElementById("win-max").addEventListener("click", () => {
    window.pywebview.api.win_maximize();
  });
  document.getElementById("win-close").addEventListener("click", () => {
    window.pywebview.api.win_close();
  });
  document.getElementById("cancel").addEventListener("click", () => {
    window.pywebview.api.cancel_convert();
  });

  /* ---------- song picker ---------- */
  const picker = document.getElementById("picker");
  const pickList = document.getElementById("pick-list");
  let pickSongs = null;
  const pickSelected = new Set();
  function pickUpdateCount(){
    document.getElementById("pick-count").textContent =
      pickSelected.size ? pickSelected.size + " selected" : "";
  }
  function pickVisible(){
    const q = document.getElementById("pick-search").value.trim().toLowerCase();
    const mode = document.getElementById("pick-sort").value;
    let rows = (pickSongs || []).filter(s =>
      !q || (s.artist + " " + s.title + " " + (s.genre || "")).toLowerCase().includes(q));
    const byText = (a, b) => a.localeCompare(b, undefined, {sensitivity: "base"});
    if (mode === "title")
      rows.sort((x, y) => byText(x.title, y.title) || byText(x.artist, y.artist));
    else if (mode === "artist")
      rows.sort((x, y) => byText(x.artist, y.artist) || byText(x.title, y.title));
    else if (mode === "year-desc")
      rows.sort((x, y) => (y.year || 0) - (x.year || 0) || byText(x.title, y.title));
    else if (mode === "year-asc")
      rows.sort((x, y) => (x.year || 0) - (y.year || 0) || byText(x.title, y.title));
    return rows;
  }
  function renderPick(){
    if (!pickSongs) return;
    pickList.innerHTML = "";
    pickVisible().forEach(s => {
      const row = document.createElement("label");
      row.className = "pick-row";
      const cb = document.createElement("input");
      cb.type = "checkbox"; cb.value = s.key;
      cb.checked = pickSelected.has(s.key);
      cb.addEventListener("change", () => {
        if (cb.checked) pickSelected.add(s.key); else pickSelected.delete(s.key);
        pickUpdateCount();
      });
      const t = document.createElement("span"); t.className = "t"; t.textContent = s.title;
      const a = document.createElement("span"); a.className = "a"; a.textContent = s.artist;
      const y = document.createElement("span"); y.className = "y";
      y.textContent = s.year || "";
      row.append(cb, t, a, y);
      pickList.appendChild(row);
    });
  }
  async function pickOpen(){
    picker.classList.remove("hidden");
    if (pickSongs) return;
    try {
      pickSongs = await window.pywebview.api.list_songs();
      renderPick();
    } catch (e) {
      pickList.innerHTML = '<div class="pick-loading">Could not load the catalog — check your connection and reopen.</div>';
    }
  }
  document.getElementById("pick").addEventListener("click", pickOpen);
  document.getElementById("pick-close").addEventListener("click", () => {
    picker.classList.add("hidden");
  });
  document.getElementById("pick-search").addEventListener("input", renderPick);
  document.getElementById("pick-sort").addEventListener("change", renderPick);
  function pickSetAll(on){
    pickVisible().forEach(s => {
      if (on) pickSelected.add(s.key); else pickSelected.delete(s.key);
    });
    renderPick();
    pickUpdateCount();
  }
  document.getElementById("pick-all").addEventListener("click", () => pickSetAll(true));
  document.getElementById("pick-none").addEventListener("click", () => pickSetAll(false));
  document.getElementById("pick-go").addEventListener("click", async () => {
    const errEl = document.getElementById("pick-error");
    const keys = Array.from(pickSelected);
    if (!keys.length){ errEl.textContent = "Tick at least one song first."; return; }
    const out = document.getElementById("out").value.trim();
    const layout = await tapLayout();
    if (!layout) return;  // cancelled the placement question; stay open
    const err = await window.pywebview.api.start_convert_selected(
      out, partsArg("pro"), partsArg("tap"), keys, layout);
    if (err){ errEl.textContent = err; return; }  // stay open so the problem is visible
    errEl.textContent = "";
    picker.classList.add("hidden");
  });
</script>
</body>
</html>"""




def resource_dir() -> Path:
    """Folder holding the bundled files: the PyInstaller temp dir when
    frozen, otherwise the folder next to this script."""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


def tools_dir() -> Path:
    """Folder holding ffmpeg.exe / keys.bin. An
    installed copy keeps them together in a tools folder beside the
    exe — one stable address, so Windows Defender learns the files
    instead of swatting a fresh temp-folder extraction every launch
    (the WinError 225 false positive). Portable and dev runs fall back
    to the bundled resources."""
    if getattr(sys, "frozen", False):
        t = Path(sys.executable).resolve().parent / "tools"
        if (t / "keys.bin").exists():
            return t
    return resource_dir()


class LogWriter(io.TextIOBase):
    """File-like sink that forwards whole lines to the GUI log, dropping
    tqdm progress-bar spam."""

    def __init__(self, q: "queue.Queue[str]"):
        self.q = q
        self.buf = ""

    def _emit(self, line: str):
        # A GUI marker ([[PF_...]]) can arrive glued to the tail of a
        # tqdm bar fragment; rescue it before the bar-spam filter below
        # drops the whole line for containing "%|". (This ate every
        # PF_SONG / PF_DONE marker in real runs: no art, no recents.)
        idx = line.find("[[PF_")
        if idx > 0:
            self._emit(line[:idx])
            line = line[idx:]
        line = line.strip()
        if line and "%|" not in line:
            self.q.put(line)

    def write(self, s):
        if not s:
            return 0
        self.buf += s
        while "\n" in self.buf:
            raw, self.buf = self.buf.split("\n", 1)
            for seg in raw.split("\r"):
                if seg.strip():
                    self._emit(seg)
        if len(self.buf) > 4000:  # tqdm bar updates with no newline yet
            self.buf = self.buf.split("\r")[-1]
        return len(s)

    def flush(self):
        pass


class Api:
    def __init__(self):
        # NOTE: every attribute on this class must stay _-prefixed.
        # pywebview builds its JS bridge by recursively walking the API
        # object's PUBLIC attributes; a public window/queue attribute
        # makes it wander into the native .NET object graph and crash
        # (Rectangle.op_Equality TypeError at startup).
        self._window = None
        self._log_q: "queue.Queue[str]" = queue.Queue()
        self._running = False
        self._installing = False
        self._cancelled = False
        self._song_seq = 0
        self._recent_seq = 0
        self._prog_done = 0
        self._prog_total = 0
        self._update_url = ""
        self._update_version = ""
        self._update_installed = False
        self._updating = False
        self._frac = 0.0
        self._songs_cache = None
        self._js_lock = threading.Lock()

    # ---------- plumbing ----------
    def _js(self, fn: str, *args):
        if self._window is None:
            return
        arg_str = ", ".join(json.dumps(a) for a in args)
        with self._js_lock:
            try:
                self._window.evaluate_js(f"{fn}({arg_str})")
            except Exception:
                pass

    def _pump(self):
        """Forward queued converter output to the page, forever.
        [[PF_PROGRESS]] done/total lines drive the progress bar instead
        of landing in the log."""
        while True:
            line = self._log_q.get()
            if line.startswith("[[PF_PROGRESS]]"):
                try:
                    done_s, total_s = line.split("]]", 1)[1].strip().split("/")
                    self._prog_done, self._prog_total = int(done_s), int(total_s)
                    self._frac = 0.0
                    self._emit_progress()
                except Exception:
                    pass
            elif line.startswith("[[PF_STEP]]"):
                try:
                    self._frac = max(self._frac, float(line.split("]]", 1)[1].strip()))
                    self._emit_progress()
                except Exception:
                    pass
            elif line.startswith("[[PF_DL]]"):
                try:
                    _tag, frac_s = line.split("]]", 1)[1].strip().split()
                    # the master.blurl download spans 36%..72% of a song
                    self._frac = max(self._frac, 0.36 + 0.36 * float(frac_s))
                    self._emit_progress()
                except Exception:
                    pass
            elif line.startswith("[[PF_SONG]]"):
                try:
                    parts = line.split("]]", 1)[1].strip().split("\t")
                    artist = parts[0] if len(parts) > 0 else ""
                    title = parts[1] if len(parts) > 1 else ""
                    art = parts[2] if len(parts) > 2 else ""
                    self._song_seq += 1
                    seq = self._song_seq
                    self._js("pfSong", artist, title, seq)
                    if art:
                        threading.Thread(
                            target=self._fetch_art, args=(seq, art), daemon=True
                        ).start()
                except Exception:
                    pass
            elif line.startswith("[[PF_SKIP]]"):
                try:
                    parts = line.split("]]", 1)[1].strip().split("\t")
                    artist = parts[0] if len(parts) > 0 else ""
                    title = parts[1] if len(parts) > 1 else ""
                    art = parts[2] if len(parts) > 2 else ""
                    folder = parts[3] if len(parts) > 3 else ""
                    kind = parts[4] if len(parts) > 4 else "skipped"
                    self._recent_seq += 1
                    seq = self._recent_seq
                    self._js("pfRecent", artist, title, seq, folder, kind)
                    self._song_seq += 1
                    sseq = self._song_seq
                    self._js("pfSkipShow", artist, title, sseq, kind)
                    if art:
                        threading.Thread(
                            target=self._fetch_art_both,
                            args=(sseq, seq, art), daemon=True
                        ).start()
                except Exception:
                    pass
            elif line.startswith("[[PF_DONE]]"):
                try:
                    parts = line.split("]]", 1)[1].strip().split("\t")
                    artist = parts[0] if len(parts) > 0 else ""
                    title = parts[1] if len(parts) > 1 else ""
                    art = parts[2] if len(parts) > 2 else ""
                    folder = parts[3] if len(parts) > 3 else ""
                    self._recent_seq += 1
                    seq = self._recent_seq
                    if self._prog_total:
                        self._js("pfProgress",
                                 round((self._prog_done + 1) * 100 / self._prog_total),
                                 self._prog_done + 1, self._prog_total)
                    self._js("pfRecent", artist, title, seq, folder)
                    if art:
                        threading.Thread(
                            target=self._fetch_art,
                            args=(seq, art, "pfRecentArt"), daemon=True
                        ).start()
                except Exception:
                    pass
            else:
                self._js("pfLog", line)

    def _emit_progress(self):
        if self._prog_total:
            pct = round((self._prog_done + self._frac) * 100 / self._prog_total)
            self._js("pfProgress", min(pct, 100), self._prog_done, self._prog_total)

    def _fetch_art(self, seq: int, url: str, target: str = "pfArt"):
        """Fetch cover art here in Python — the same network path the
        converter itself uses for album.jpg — and hand it to the page as
        a data URI. Hotlinking the CDN from inside the page proved
        unreliable (the art simply never appeared)."""
        try:
            import requests

            r = requests.get(url, timeout=10, headers={"User-Agent": "PanFestival"})
            r.raise_for_status()
            ctype = r.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
            b64 = base64.b64encode(r.content).decode("ascii")
            self._js(target, seq, f"data:{ctype};base64,{b64}")
        except Exception:
            pass

    def _fetch_art_both(self, hero_seq: int, recent_seq: int, url: str):
        """One fetch that feeds both the hero art (pfArt) and a rail
        row (pfRecentArt) — skipped songs show in both places."""
        try:
            import requests

            r = requests.get(url, timeout=10, headers={"User-Agent": "PanFestival"})
            r.raise_for_status()
            ctype = r.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
            uri = f"data:{ctype};base64," + base64.b64encode(r.content).decode("ascii")
            self._js("pfArt", hero_seq, uri)
            self._js("pfRecentArt", recent_seq, uri)
        except Exception:
            pass

    # ---------- page calls ----------
    # ---------- window controls (frameless title bar) ----------
    def get_geometry(self):
        # Window rect in logical units, for the page's drag-resize grips.
        try:
            if self._window is None:
                return None
            return {"x": self._window.x, "y": self._window.y,
                    "width": self._window.width,
                    "height": self._window.height}
        except Exception:
            return None

    def set_geometry(self, x, y, width, height):
        # Move before resize so west/north drags keep the far edge put.
        try:
            if self._window is not None:
                self._window.move(int(x), int(y))
                self._window.resize(int(width), int(height))
        except Exception:
            pass
        return None

    def open_folder(self, path):
        # Recently Downloaded click: open the song's folder in Explorer.
        try:
            if path and Path(str(path)).is_dir():
                os.startfile(str(path))  # noqa: S606 - user's own folder
        except Exception:
            pass
        return None

    # ---------- auto-update ----------
    def update_dismiss(self):
        return True

    def update_accept(self):
        if self._updating or self._running or not self._update_url:
            return False
        self._updating = True
        threading.Thread(target=self._do_update, daemon=True).start()
        return True

    def _fetch_update(self):
        """GET the latest GitHub release and pick this copy's update.
        Returns (version, url), or None when already current. Raises on
        any fetch failure, so callers can tell 'current' from 'unknown'."""
        import requests

        r = requests.get(
            f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
            timeout=10, headers={"User-Agent": "PanFestival"})
        if r.status_code != 200:
            raise RuntimeError(f"GitHub answered {r.status_code}")
        return _pick_update(r.json(), APP_VERSION, _is_installed())

    def check_update_now(self):
        """Manual check from the About tab. Returns 'update' (the
        prompt modal has been shown), 'current', or 'error'."""
        try:
            picked = self._fetch_update()
        except Exception:
            return "error"
        if not picked:
            return "current"
        self._update_version, self._update_url = picked
        self._update_installed = _is_installed()
        if not self._update_url:
            return "current"
        try:
            self._js("pfUpdatePrompt", self._update_version)
        except Exception:
            return "error"
        return "update"

    def _check_update(self):
        """At launch: stamp the version into the About tab, then (frozen
        builds only) ask GitHub for the latest release. Any failure —
        offline, no release yet, rate limit — stays silent."""
        time.sleep(3)
        try:
            self._js("pfVersion", APP_VERSION)
        except Exception:
            pass
        if not getattr(sys, "frozen", False):
            return
        try:
            picked = self._fetch_update()
            if picked:
                self._update_version, self._update_url = picked
                self._update_installed = _is_installed()
                if self._update_url:
                    self._js("pfUpdatePrompt", self._update_version)
        except Exception:
            pass

    def _do_update(self):
        """Portable copies: download the new exe, then hand the swap to
        a windowless VBScript helper run by wscript.exe (no console
        window ever appears) — a running exe can't overwrite itself,
        so the helper retries the copy until this process has exited,
        relaunches the app, and verifies the relaunch via the
        heartbeat file main() writes once its window exists; a launch
        that never gets that far (the PyInstaller DLL error dialog)
        is killed and retried. Installed copies: download
        PanFestival-Setup.exe and run it (it asks for admin, installs
        over the top, and offers to relaunch), then exit so no file
        is locked."""
        import subprocess

        try:
            import requests

            fname = (f"PanFestival-Setup-{self._update_version}.exe"
                     if self._update_installed
                     else f"PanFestival-{self._update_version}.exe")
            tmp = Path(tempfile.gettempdir()) / fname
            with requests.get(self._update_url, stream=True, timeout=30,
                              headers={"User-Agent": "PanFestival"}) as r:
                r.raise_for_status()
                total = int(r.headers.get("Content-Length") or 0)
                got, last = 0, -1
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1 << 18):
                        f.write(chunk)
                        got += len(chunk)
                        if total:
                            pct = got * 100 // total
                            if pct != last:
                                last = pct
                                self._js("pfUpdateProgress", pct)
            if tmp.stat().st_size < 1_000_000:
                raise ValueError("downloaded file too small to be the app")
            self._js("pfUpdateProgress", 100)
            if self._update_installed:
                subprocess.Popen(
                    [str(tmp), "/CLOSEAPPLICATIONS"],
                    creationflags=0x08000000 | 0x00000008,
                    close_fds=True)
                time.sleep(0.6)
                if self._window is not None:
                    self._window.destroy()
                os._exit(0)
            target = Path(sys.executable)
            tmpdir = Path(tempfile.gettempdir())
            heartbeat = tmpdir / "panfestival-launched.txt"

            def vbs_str(p):
                return '"' + str(p).replace('"', '""') + '"'

            # Windowless helper (wscript.exe has no console at all, so
            # no CMD window ever flashes), hardened after the 1.0.6
            # live test: (1) On Error Resume Next runs top to bottom —
            # the old script re-enabled hard errors for the retry
            # block, so one failed relaunch surfaced as a Windows
            # Script Host popup; this one can never show a dialog.
            # (2) Every step is logged to panfestival-update.log in
            # Temp, so a failure leaves evidence instead of a shrug.
            # (3) The copy is verified (target exists, size matches
            # the download) before any launch. (4) Before each launch
            # the helper waits for the target file to be present —
            # in the 1.0.6 test the swapped exe was missing by the
            # second attempt, unexplained — and logs what it finds.
            # (5) Launches go through explorer.exe, mimicking the
            # double-click that has always worked, instead of a
            # script-parented start. (6) Five attempts with a growing
            # settle; a launch that writes no heartbeat within 25s
            # died before Python ran (the bootloader DLL dialog) and
            # is killed before the next try. The script is written as
            # raw bytes so Windows text translation can't double its
            # line endings. The downloaded exe is deleted at the end
            # either way; the .vbs and .log stay in Temp and are
            # overwritten by the next update.
            log_file = tmpdir / "panfestival-update.log"
            helper = tmpdir / "panfestival-update.vbs"
            vbs_lines = [
                "Option Explicit",
                "On Error Resume Next",
                "Dim fso, shell, tmpFile, targetFile, hbFile, logFile, imgName",
                f"tmpFile = {vbs_str(tmp)}",
                f"targetFile = {vbs_str(target)}",
                f"hbFile = {vbs_str(heartbeat)}",
                f"logFile = {vbs_str(log_file)}",
                f"imgName = {vbs_str(target.name)}",
                'Set fso = CreateObject("Scripting.FileSystemObject")',
                'Set shell = CreateObject("WScript.Shell")',
                "Sub Log(msg)",
                "  Dim lf",
                "  Set lf = fso.OpenTextFile(logFile, 8, True)",
                '  lf.WriteLine Now & " " & msg',
                "  lf.Close",
                "End Sub",
                'Call Log("helper start target=" & targetFile)',
                "If fso.FileExists(hbFile) Then fso.DeleteFile hbFile, True",
                "Err.Clear",
                "Dim srcSize, tries, copied",
                "srcSize = fso.GetFile(tmpFile).Size",
                "copied = False",
                "tries = 0",
                "Do While tries < 120",
                "  Err.Clear",
                "  fso.CopyFile tmpFile, targetFile, True",
                "  If Err.Number = 0 Then",
                "    If fso.FileExists(targetFile) Then",
                "      If fso.GetFile(targetFile).Size = srcSize Then copied = True",
                "    End If",
                "  End If",
                "  If copied Then Exit Do",
                "  tries = tries + 1",
                "  WScript.Sleep 1000",
                "Loop",
                'Call Log("copy ok=" & copied & " tries=" & tries)',
                "Dim attempt, waited, ok, settle",
                "ok = False",
                "For attempt = 1 To 5",
                "  settle = 2000 + attempt * 1500",
                "  WScript.Sleep settle",
                "  waited = 0",
                "  Do While waited < 30",
                "    If fso.FileExists(targetFile) Then Exit Do",
                "    WScript.Sleep 1000",
                "    waited = waited + 1",
                "  Loop",
                "  If Not fso.FileExists(targetFile) Then",
                '    Call Log("attempt " & attempt & ": target missing after 30s wait")',
                "  Else",
                '    shell.Run "explorer.exe """ & targetFile & """", 1, False',
                '    Call Log("attempt " & attempt & ": launched via explorer err=" & Err.Number)',
                "    Err.Clear",
                "    waited = 0",
                "    Do While waited < 25",
                "      WScript.Sleep 1000",
                "      waited = waited + 1",
                "      If fso.FileExists(hbFile) Then",
                "        ok = True",
                "        Exit Do",
                "      End If",
                "    Loop",
                '    Call Log("attempt " & attempt & ": heartbeat=" & ok)',
                "    If ok Then Exit For",
                '    shell.Run "taskkill /f /im """ & imgName & """", 0, True',
                "    Err.Clear",
                "  End If",
                "Next",
                "fso.DeleteFile tmpFile, True",
                'Call Log("helper end ok=" & ok)',
            ]
            helper.write_bytes(
                ("\r\n".join(vbs_lines) + "\r\n").encode("ascii"))
            subprocess.Popen(
                ["wscript.exe", str(helper)],
                creationflags=0x08000000 | 0x00000008,
                close_fds=True)
            time.sleep(0.6)
            if self._window is not None:
                self._window.destroy()
            os._exit(0)
        except Exception:
            self._updating = False
            try:
                self._js("pfUpdateFailed")
            except Exception:
                pass

    def set_log_open(self, open_):
        # The log opens inside the existing window now — the flex layout
        # shrinks the hero (fitArt remeasures the art) instead of growing
        # the window past the screen edge and cutting off the bottom.
        return None

    def win_minimize(self):
        if self._window is not None:
            self._window.minimize()

    def win_maximize(self):
        if self._window is not None:
            self._maxed = not getattr(self, "_maxed", False)
            if self._maxed:
                self._window.maximize()
            else:
                self._window.restore()

    def win_close(self):
        if self._window is not None:
            self._window.destroy()

    def browse(self):
        dialog = getattr(webview, "FOLDER_DIALOG", None)
        if dialog is None:  # pywebview >= 6 enum name
            dialog = webview.FileDialog.FOLDER
        try:
            result = self._window.create_file_dialog(dialog)
        except Exception:
            return ""
        if result:
            return str(result[0]).replace("/", "\\")
        return ""

    def install_stsuite(self):
        if self._installing:
            return
        self._installing = True
        self._js("pfInstallBusy", True)
        self._js("pfLog", "— Checking for the latest STSuite release… —")

        def worker():
            try:
                import requests

                rel = requests.get(
                    STSUITE_API, headers={"User-Agent": "PanFestival"}, timeout=30
                ).json()
                tag = rel.get("tag_name") or "latest"
                asset = next(
                    (a for a in rel.get("assets", [])
                     if a.get("name", "").lower().endswith("setup.exe")),
                    None,
                )
                if asset is None:
                    self._log_q.put(
                        "No STSuite Setup.exe found in the latest release — "
                        "grab it manually: github.com/iamjrmh/STSuite/releases"
                    )
                    return
                dest = Path(tempfile.gettempdir()) / asset["name"]
                self._log_q.put(f"Downloading STSuite {tag} setup…")
                with requests.get(asset["browser_download_url"], stream=True, timeout=120) as r:
                    r.raise_for_status()
                    total = int(r.headers.get("Content-Length") or 0)
                    got = 0
                    with open(dest, "wb") as f:
                        for chunk in r.iter_content(chunk_size=1 << 20):
                            f.write(chunk)
                            got += len(chunk)
                            if total:
                                self._js("pfDownloadProgress", round(got * 100 / total))
                self._log_q.put("Launching the STSuite installer — follow its steps "
                               "(pick Steam; it installs BepInEx + STSuite for you).")
                os.startfile(dest)  # noqa: S606 - official STSuite installer, user-clicked
            except Exception as e:
                self._log_q.put(f"STSuite install failed: {e}")
            finally:
                self._installing = False
                self._js("pfInstallBusy", False)

        threading.Thread(target=worker, daemon=True).start()

    def cancel_convert(self):
        if self._running:
            import panfestival_lib

            panfestival_lib.CANCEL_REQUESTED = True
            self._cancelled = True
            self._js("pfStatus", "Cancelling… the current song finishes first, then it stops.")

    def list_songs(self):
        """The full Festival catalog for the song picker (cached after
        the first fetch). Returns [{key, artist, title}, …]."""
        if self._songs_cache is not None:
            return self._songs_cache
        import requests

        import panfestival_lib as lib

        data = requests.get(lib.SPARK_TRACKS_URL, timeout=60).json()
        songs = []
        for key, track in lib.iter_track_entries(data):
            artist = lib.first_str(
                track, ("an", "artist", "artistName", "artist_name", "ar")) or ""
            title = lib.first_str(track, ("tt", "title", "name", "sn")) or key
            songs.append({"key": key, "artist": artist, "title": title,
                          "year": track.get("ry") or "",
                          "genre": (track.get("ge") or [""])[0]})
        songs.sort(key=lambda s: (s["artist"].lower(), s["title"].lower()))
        self._songs_cache = songs
        return songs

    # ---------- remembered Tap-folder placement ----------
    # Kept in %APPDATA%\PanFestival\settings.json — the page's
    # localStorage does not persist under WebView2's hosted origin, so
    # the Python side owns this preference.
    def _settings_path(self) -> Path:
        base = Path(os.environ.get("APPDATA") or Path.home())
        return base / "PanFestival" / "settings.json"

    def get_tap_layout(self):
        try:
            data = json.loads(self._settings_path().read_text(encoding="utf-8"))
            v = data.get("tap_layout")
            return v if v in ("inside", "parent") else ""
        except Exception:
            return ""

    def set_tap_layout(self, value):
        try:
            p = self._settings_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            data = {}
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8"))
            if value in ("inside", "parent"):
                data["tap_layout"] = value
            else:
                data.pop("tap_layout", None)
            p.write_text(json.dumps(data), encoding="utf-8")
        except Exception:
            pass
        return True

    def start_convert(self, out: str, pro_arg: str, tap_arg: str,
                      tap_layout: str = "inside"):
        return self._start_convert(out, pro_arg, tap_arg, None, tap_layout)

    def start_convert_selected(self, out: str, pro_arg: str, tap_arg: str,
                               keys, tap_layout: str = "inside"):
        if not keys:
            return "No songs selected."
        fd, path = tempfile.mkstemp(prefix="panfestival_only_", suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(str(k) for k in keys))
        return self._start_convert(out, pro_arg, tap_arg, path, tap_layout)

    def _start_convert(self, out: str, pro_arg: str, tap_arg: str,
                       only_file, tap_layout: str = "inside"):
        """Returns an error string for the page to show, or None."""
        if self._running:
            return None
        out = (out or "").strip()
        if not out:
            return "Choose an output folder first."
        if pro_arg == "none" and tap_arg == "none":
            return "Tick at least one entry type first."

        base = tools_dir()
        keys = base / "keys.bin"
        if not keys.exists():
            keys = Path(__file__).resolve().parent / "keys.bin"
        if not keys.exists():
            return "keys.bin not found next to the app — cannot run."
        # Bundled tools first on PATH so the converter finds ffmpeg.
        os.environ["PATH"] = str(base) + os.pathsep + os.environ.get("PATH", "")

        import panfestival_lib

        panfestival_lib.CANCEL_REQUESTED = False
        self._cancelled = False
        self._running = True
        self._js("pfBusy", True)
        self._js("pfStatus", "Running… this can take a while on a big update.")
        self._js("pfLog", f"— Starting: out={out}  pro={pro_arg}  tap={tap_arg} —")

        def worker():
            old_out, old_err = sys.stdout, sys.stderr
            writer = LogWriter(self._log_q)
            sys.stdout = writer
            sys.stderr = writer
            try:
                argv = [
                    "panfestival.py",
                    "--keys-bin", str(keys),
                    "--out", out,
                    "--stsuite",
                    "--pro", pro_arg,
                    "--tap", tap_arg,
                    "--tap-layout", tap_layout if tap_layout in ("inside", "parent") else "inside",
                    "--progress",
                ]
                if only_file:
                    argv += ["--only-file", only_file]
                sys.argv = argv
                panfestival_lib.main()
                self._log_q.put("— Done —")
            except SystemExit as e:
                self._log_q.put(f"— Exited ({e.code}) —")
            except Exception as e:  # keep the app alive on any failure
                self._log_q.put(f"— ERROR: {e} —")
            finally:
                sys.stdout, sys.stderr = old_out, old_err
                if only_file:
                    try:
                        os.unlink(only_file)
                    except OSError:
                        pass
                self._running = False
                self._js("pfBusy", False)
                if self._cancelled:
                    self._js("pfStatus",
                             "Cancelled. Everything finished before the stop is in your library.")
                else:
                    self._js("pfStatus", "Finished. You can close this window.")

        threading.Thread(target=worker, daemon=True).start()
        return None


def main():
    api = Api()
    window = webview.create_window(
        "PanFestival",
        html=HTML,
        js_api=api,
        width=1534,
        height=1079,
        min_size=(1020, 700),
        frameless=True,
    )
    api._window = window
    # Launch heartbeat: the update helper polls for this file to prove
    # a relaunched copy actually got its window up (a bootloader-level
    # failure never reaches Python, so it never writes one).
    try:
        (Path(tempfile.gettempdir())
         / "panfestival-launched.txt").write_text(
            APP_VERSION, encoding="ascii")
    except Exception:
        pass
    threading.Thread(target=api._check_update, daemon=True).start()
    # No native frame is restored: it drew in the Windows accent color
    # (the blue outline Dalton rejected). Resizing runs entirely through
    # the page's invisible edge/corner grips, which track the pointer in
    # JS and resize via Api.get_geometry / Api.set_geometry.
    threading.Thread(target=api._pump, daemon=True).start()
    webview.start(gui="edgechromium")


if __name__ == "__main__":
    main()
