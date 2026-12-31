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
APP_VERSION = "1.0.3"
GITHUB_REPO = "panhead2016/PanFestival"


def _parse_version(tag: str):
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)", str(tag).strip())
    return tuple(int(x) for x in m.groups()) if m else None


def _pick_update(release, current: str, installed: bool = False):
    """(version, download URL) when a GitHub release dict offers a newer
    build than `current`, else None. Asset names are matched EXACTLY:
    installed copies take PanFestival-Setup.exe, portable copies take
    PanFestival.exe — a release carrying both can never feed the
    installer to a portable copy or the other way round. (The 1.0.1
    picker took the first .exe it saw; releases must therefore keep
    PanFestival.exe as the FIRST uploaded asset for its sake.)"""
    remote = _parse_version(release.get("tag_name", ""))
    local = _parse_version(current)
    if remote is None or local is None or remote <= local:
        return None
    want = "panfestival-setup.exe" if installed else "panfestival.exe"
    for asset in release.get("assets", []):
        if str(asset.get("name", "")).lower() == want:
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
  #tapask-each-row.hidden{display:none;}
  #tapask-each-row{margin-top:10px;}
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
  .set-control{flex:none; text-align:right;}
  .set-value{display:block; color:var(--muted); font-size:13px;
    margin-bottom:8px;}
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
      <div class="update-btns hidden" id="tapask-each-row">
        <button class="update-btn" id="tapask-each">Ask me each time</button>
      </div>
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
          </div>
          <div class="set-control">
            <span class="set-value" id="tapask-state">ask each time</span>
            <button class="update-btn" id="tapask-change">Change…</button>
          </div>
        </div>
      </div>
      <div id="pane-about" class="hidden">
        <div class="wordmark about-brand">Pan<span>Festival</span></div>
        <div class="update-text">Version <span id="about-ver"></span> · Panhead Industries</div>
        <div class="update-text about-blurb">Turns Fortnite Festival Jam Tracks into ready-to-play songs for Clone Hero, YARG and Stage Tour — charts, stems, artwork and all.<br><br>Forged in Tennessee by one guy, out of love, spite, and an almost unreasonable attention to folder names.</div>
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
  let tapAskSettings = false;  // dialog opened from the footer, not Convert
  async function pfTapState(known){
    let saved = known || "";
    if (!known){
      try{ saved = await window.pywebview.api.get_tap_layout(); }catch(e){}
    }
    const label = saved === "inside" ? "inside output folder"
      : saved === "parent" ? "parent folder" : "ask each time";
    document.getElementById("tapask-state").textContent = label;
  }
  function tapAskShow(settings){
    tapAskSettings = settings;
    document.getElementById("tapask-remember-row").style.display =
      settings ? "none" : "";
    document.getElementById("tapask-each-row").classList.toggle(
      "hidden", !settings);
    document.getElementById("tapask").classList.remove("hidden");
  }
  function tapAskDone(choice){
    document.getElementById("tapask").classList.add("hidden");
    let saved = false;
    if (choice){
      // From Settings this IS the saved setting; from Convert it only
      // sticks when "Remember my choice" was ticked.
      if (tapAskSettings || document.getElementById("tapask-remember").checked){
        try{ window.pywebview.api.set_tap_layout(choice); }catch(e){}
        saved = true;
      }
    }
    pfTapState(saved ? choice : undefined);
    if (tapAskResolve){ const r = tapAskResolve; tapAskResolve = null; r(choice); }
  }
  document.getElementById("tapask-inside").addEventListener("click", () => tapAskDone("inside"));
  document.getElementById("tapask-parent").addEventListener("click", () => tapAskDone("parent"));
  document.getElementById("tapask-cancel").addEventListener("click", () => tapAskDone(null));
  document.getElementById("tapask-each").addEventListener("click", () => {
    try{ window.pywebview.api.set_tap_layout(""); }catch(e){}
    tapAskDone(null);
  });
  document.getElementById("tapask-change").addEventListener("click", () => tapAskShow(true));
  async function tapLayout(){
    const n = PARTS.filter(p => document.getElementById("tap-"+p).checked).length;
    if (n < 2) return "inside";
    let saved = "";
    try{ saved = await window.pywebview.api.get_tap_layout(); }catch(e){}
    if (saved === "inside" || saved === "parent") return saved;
    document.getElementById("tapask-remember").checked = false;
    tapAskShow(false);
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
        a detached .bat — a running exe can't overwrite itself, so the
        helper retries the copy until this process has exited,
        relaunches the app, and deletes itself. Installed copies:
        download PanFestival-Setup.exe and run it (it asks for admin,
        installs over the top, and offers to relaunch), then exit so
        no file is locked."""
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
            helper = Path(tempfile.gettempdir()) / "panfestival-update.bat"
            helper.write_text(
                "@echo off\r\n"
                "set TRIES=0\r\n"
                ":retry\r\n"
                f'copy /y "{tmp}" "{target}" >nul 2>&1\r\n'
                "if not errorlevel 1 goto launch\r\n"
                "set /a TRIES+=1\r\n"
                "if %TRIES% geq 90 goto cleanup\r\n"
                "timeout /t 1 /nobreak >nul\r\n"
                "goto retry\r\n"
                ":launch\r\n"
                f'start "" "{target}"\r\n'
                ":cleanup\r\n"
                f'del "{tmp}" >nul 2>&1\r\n'
                'del "%~f0"\r\n',
                encoding="ascii")
            subprocess.Popen(
                ["cmd", "/c", str(helper)],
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
    threading.Thread(target=api._check_update, daemon=True).start()
    # No native frame is restored: it drew in the Windows accent color
    # (the blue outline Dalton rejected). Resizing runs entirely through
    # the page's invisible edge/corner grips, which track the pointer in
    # JS and resize via Api.get_geometry / Api.set_geometry.
    threading.Thread(target=api._pump, daemon=True).start()
    webview.start(gui="edgechromium")


if __name__ == "__main__":
    main()
