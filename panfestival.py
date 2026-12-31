#!/usr/bin/env python3
"""
PanFestival — Fortnite Festival song converter.
Converts Jam Tracks into song folders that play in Clone Hero, YARG,
Stage Tour and anywhere else that reads this format.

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

blurlconvert.exe, ffmpeg.exe and keys.bin are bundled inside the EXE
(extracted to a temp folder at launch) and run windowless — no
PowerShell, no console flashes. Branding is PanGen-family (cast iron +
amber) with PanFestival's own skillet-guitar mark.
"""

import io
import os
import queue
import sys
import tempfile
import threading
from pathlib import Path

import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, ttk

# Design tokens — cast iron + amber, matching PanGen
BG = "#16120E"
CARD = "#211A13"
MUTED_BG = "#2E2417"
BORDER = "#4A3820"
PRIMARY = "#6B4A1F"
PRIMARY_HOVER = "#86602A"
ACCENT = "#F2A93B"
ACCENT_HOVER = "#FFBE55"
ACCENT_TEXT = "#1A1206"
FLAME = "#E2641E"
FG = "#F7ECD7"
MUTED = "#B49B78"
LOG_BG = "#0E0B08"
LOG_FG = "#E8DCC4"

STSUITE_API = "https://api.github.com/repos/iamjrmh/STSuite/releases/latest"

PLACEHOLDER = "Choose where to save the songs!"


def resource_dir() -> Path:
    """Folder holding the bundled files: the PyInstaller temp dir when
    frozen, otherwise the folder next to this script."""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


def _mix(c1: str, c2: str, t: float) -> str:
    a = tuple(int(c1[i:i + 2], 16) for i in (1, 3, 5))
    b = tuple(int(c2[i:i + 2], 16) for i in (1, 3, 5))
    return "#" + "".join(f"{round(x + (y - x) * t):02X}" for x, y in zip(a, b))


class LogWriter(io.TextIOBase):
    """File-like sink that forwards whole lines to the GUI log, dropping
    tqdm progress-bar spam."""

    def __init__(self, q: "queue.Queue[str]"):
        self.q = q
        self.buf = ""

    def write(self, s):
        if not s:
            return 0
        self.buf += s
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            line = line.split("\r")[-1].strip()
            if line and "%|" not in line:
                self.q.put(line)
        if len(self.buf) > 4000:  # tqdm bar updates with no newline yet
            self.buf = self.buf.split("\r")[-1]
        return len(s)

    def flush(self):
        pass


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("PanFestival")
        self.geometry("820x720")
        self.minsize(700, 580)
        self.configure(bg=BG)

        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(
            "PF.Horizontal.TProgressbar",
            troughcolor=MUTED_BG, background=ACCENT,
            bordercolor=BG, lightcolor=ACCENT, darkcolor=ACCENT, thickness=6,
        )

        families = set(tkfont.families(self))
        display_font = "Righteous" if "Righteous" in families else "Segoe UI"
        body_font = "Poppins" if "Poppins" in families else "Segoe UI"
        self.f_title = (display_font, 30, "bold")
        self.f_sub = (body_font, 10)
        self.f_label = (body_font, 11, "bold")
        self.f_body = (body_font, 10)
        self.f_small = (body_font, 9)
        self.f_log = ("Consolas", 9)
        self.body_font = body_font

        self.log_q: "queue.Queue[str]" = queue.Queue()
        self.running = False
        self.installing = False
        self.logo_img = self._load_logo()
        if self.logo_img is not None:
            try:
                self.iconphoto(True, self.logo_img)
            except Exception:
                pass

        # ---------- header ----------
        self.strip = tk.Canvas(self, height=5, highlightthickness=0, bg=BG, bd=0)
        self.strip.pack(fill="x")
        self.strip.bind("<Configure>", self._draw_strip)

        header = tk.Frame(self, bg=BG)
        header.pack(fill="x", padx=22, pady=(16, 6))
        titles = tk.Frame(header, bg=BG)
        titles.pack(side="left")
        tk.Label(titles, text="PanFestival", font=self.f_title, fg=FG, bg=BG).pack(anchor="w")
        tk.Label(
            titles,
            text="Fortnite Festival song converter — for Clone Hero, YARG, Stage Tour & more",
            font=self.f_sub, fg=ACCENT, bg=BG,
        ).pack(anchor="w")

        # ---------- library folder card ----------
        card1 = self._card()
        self._card_title(card1, "Library folder")
        tk.Label(
            card1,
            text="Pro songs go in this folder. Tap parts land here too, or in folders beside it.",
            font=self.f_small, fg=MUTED, bg=CARD,
        ).pack(anchor="w", pady=(0, 6))
        row = tk.Frame(card1, bg=CARD)
        row.pack(fill="x")
        self.out_var = tk.StringVar(value=PLACEHOLDER)
        self.entry = tk.Entry(
            row, textvariable=self.out_var, font=self.f_body,
            bg=MUTED_BG, fg=MUTED, insertbackground=FG, relief="flat",
            highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT,
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=6)
        self.entry.bind("<FocusIn>", self._placeholder_in)
        self.entry.bind("<FocusOut>", self._placeholder_out)
        browse_btn = tk.Button(
            row, text="Browse…", font=self.f_body, command=self.browse,
            bg=PRIMARY, fg=FG, activebackground=PRIMARY_HOVER, activeforeground=FG,
            relief="flat", cursor="hand2", padx=14, pady=6,
        )
        browse_btn.pack(side="left", padx=(8, 0))
        self._hover(browse_btn, PRIMARY, PRIMARY_HOVER)

        # ---------- entry picker card ----------
        card2 = self._card()
        self._card_title(card2, "Entries to create")
        cols = tk.Frame(card2, bg=CARD)
        cols.pack(fill="x", pady=(6, 2))
        self.pro_vars = self._part_group(
            cols, "PRO", "plastic instruments", default=True,
            note="Filed in the library folder above, no label.",
        )
        self.tap_vars = self._part_group(
            cols, "TAP", "pad charts", default=False,
            note="One part selected: its songs land in the library\n"
                 "folder itself, tagged (Tap). Two or more: each part\n"
                 "gets its own folder, e.g. “Fortnite Festival - Tap Guitar”.",
            disclaimer="Tap parts are only playable in Stage Tour with STSuite.",
        )

        # ---------- STSuite card ----------
        card3 = self._card()
        row3 = tk.Frame(card3, bg=CARD)
        row3.pack(fill="x")
        left = tk.Frame(row3, bg=CARD)
        left.pack(side="left", fill="x", expand=True)
        self._card_title(left, "STSuite")
        tk.Label(
            left,
            text="Free Stage Tour mod by JURMR. Needed for Tap parts — its installer "
                 "also sets up BepInEx and finds your game.",
            font=self.f_small, fg=MUTED, bg=CARD, wraplength=480, justify="left",
        ).pack(anchor="w")
        self.stsuite_btn = tk.Button(
            row3, text="Install STSuite", font=self.f_body, command=self.install_stsuite,
            bg=PRIMARY, fg=FG, activebackground=PRIMARY_HOVER, activeforeground=FG,
            relief="flat", cursor="hand2", padx=14, pady=6,
        )
        self.stsuite_btn.pack(side="right")
        self._hover(self.stsuite_btn, PRIMARY, PRIMARY_HOVER)

        # ---------- run row ----------
        run_row = tk.Frame(self, bg=BG)
        run_row.pack(fill="x", padx=22, pady=(14, 4))
        self.run_btn = tk.Button(
            run_row, text="Convert / Update Library", font=(body_font, 13, "bold"),
            command=self.start, bg=ACCENT, fg=ACCENT_TEXT,
            activebackground=ACCENT_HOVER, activeforeground=ACCENT_TEXT,
            relief="flat", cursor="hand2", padx=26, pady=11,
        )
        self.run_btn.pack(side="left")
        self._hover(self.run_btn, ACCENT, ACCENT_HOVER)
        self.status = tk.StringVar(value="Ready — songs already in the library are skipped.")
        tk.Label(
            run_row, textvariable=self.status, font=self.f_body,
            fg=MUTED, bg=BG, wraplength=420, justify="left",
        ).pack(side="left", padx=12)

        self.progress = ttk.Progressbar(
            self, mode="indeterminate", style="PF.Horizontal.TProgressbar",
        )
        self.progress.pack(fill="x", padx=22, pady=(6, 0))

        # ---------- log ----------
        log_frame = tk.Frame(self, bg=BORDER)
        log_frame.pack(fill="both", expand=True, padx=22, pady=(10, 6))
        self.log = tk.Text(
            log_frame, wrap="word", state="disabled", font=self.f_log,
            bg=LOG_BG, fg=LOG_FG, insertbackground=FG, relief="flat",
            padx=10, pady=8,
        )
        self.log.pack(fill="both", expand=True, padx=1, pady=1)

        tk.Label(
            self, text="Panhead Industries", font=self.f_small, fg=MUTED, bg=BG,
        ).pack(pady=(0, 10))

        self.after(100, self.drain_log)

    # ---------- building blocks ----------
    def _load_logo(self):
        for base in (resource_dir(), Path(__file__).resolve().parent):
            p = base / "panfestival_logo.png"
            if p.exists():
                try:
                    img = tk.PhotoImage(file=str(p))
                    factor = max(1, img.width() // 76)
                    if factor > 1:
                        img = img.subsample(factor)
                    return img
                except Exception:
                    return None
        return None

    def _draw_strip(self, event):
        self.strip.delete("all")
        w = max(event.width, 2)
        for x in range(w):
            self.strip.create_line(x, 0, x, 5, fill=_mix(ACCENT, FLAME, x / w))

    def _card(self) -> tk.Frame:
        outer = tk.Frame(self, bg=BORDER)
        outer.pack(fill="x", padx=22, pady=(10, 0))
        card = tk.Frame(outer, bg=CARD, padx=14, pady=12)
        card.pack(fill="both", expand=True, padx=1, pady=1)
        return card

    def _card_title(self, parent, text):
        row = tk.Frame(parent, bg=parent["bg"])
        row.pack(anchor="w", fill="x")
        tk.Frame(row, bg=ACCENT, width=4, height=16).pack(side="left", pady=2)
        tk.Label(row, text=text, font=self.f_label, fg=FG, bg=parent["bg"]).pack(
            side="left", padx=(8, 0))

    @staticmethod
    def _hover(btn, normal, hover):
        def on_enter(_e):
            if str(btn["state"]) != "disabled":
                btn.configure(bg=hover)

        def on_leave(_e):
            if str(btn["state"]) != "disabled":
                btn.configure(bg=normal)

        btn.bind("<Enter>", on_enter)
        btn.bind("<Leave>", on_leave)

    def _part_group(self, parent, title, subtitle, default, note, disclaimer=None):
        group = tk.Frame(parent, bg=CARD)
        group.pack(side="left", fill="both", expand=True, padx=(0, 10))
        tk.Label(
            group, text=f"{title}  ·  {subtitle}", font=self.f_label, fg=ACCENT, bg=CARD,
        ).pack(anchor="w", pady=(0, 4))
        vars_ = {}
        for part in ("guitar", "bass", "drums", "vocals"):
            var = tk.BooleanVar(value=default)
            vars_[part] = var
            cb = tk.Checkbutton(
                group, text=f"{title.capitalize()} - {part.capitalize()}", variable=var,
                font=self.f_body, bg=CARD, fg=FG, selectcolor=MUTED_BG,
                activebackground=CARD, activeforeground=FG,
                anchor="w", cursor="hand2", padx=6, pady=3,
            )
            cb.pack(fill="x", pady=1)
            cb.bind("<Enter>", lambda _e, w=cb: w.configure(bg=MUTED_BG))
            cb.bind("<Leave>", lambda _e, w=cb: w.configure(bg=CARD))
        tk.Label(
            group, text=note, font=self.f_small, fg=MUTED, bg=CARD, justify="left",
        ).pack(anchor="w", pady=(5, 0))
        if disclaimer:
            tk.Label(
                group, text=disclaimer, font=(self.body_font, 9, "bold"),
                fg=ACCENT, bg=CARD, justify="left", wraplength=320,
            ).pack(anchor="w", pady=(3, 0))
        return vars_

    # ---------- placeholder ----------
    def _placeholder_in(self, _event=None):
        if self.out_var.get() == PLACEHOLDER:
            self.out_var.set("")
            self.entry.configure(fg=FG)

    def _placeholder_out(self, _event=None):
        if not self.out_var.get().strip():
            self.out_var.set(PLACEHOLDER)
            self.entry.configure(fg=MUTED)

    def library_path(self) -> str:
        value = self.out_var.get().strip()
        return "" if value == PLACEHOLDER else value

    def browse(self):
        chosen = filedialog.askdirectory(initialdir=self.library_path() or str(Path.home()))
        if chosen:
            self.out_var.set(chosen.replace("/", "\\"))
            self.entry.configure(fg=FG)

    # ---------- log plumbing ----------
    def log_line(self, line: str):
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def drain_log(self):
        try:
            while True:
                self.log_line(self.log_q.get_nowait())
        except queue.Empty:
            pass
        self.after(100, self.drain_log)

    @staticmethod
    def _parts_arg(vars_):
        chosen = [name for name, var in vars_.items() if var.get()]
        return ",".join(chosen) if chosen else "none"

    # ---------- STSuite installer ----------
    def install_stsuite(self):
        if self.installing:
            return
        self.installing = True
        self.stsuite_btn.configure(state="disabled", bg=MUTED_BG, fg=MUTED)
        self.progress.start(12)
        self.log_line("— Checking for the latest STSuite release… —")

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
                    self.log_q.put(
                        "No STSuite Setup.exe found in the latest release — "
                        "grab it manually: github.com/iamjrmh/STSuite/releases"
                    )
                    return
                dest = Path(tempfile.gettempdir()) / asset["name"]
                self.log_q.put(f"Downloading STSuite {tag} setup…")
                with requests.get(asset["browser_download_url"], stream=True, timeout=120) as r:
                    r.raise_for_status()
                    with open(dest, "wb") as f:
                        for chunk in r.iter_content(chunk_size=1 << 20):
                            f.write(chunk)
                self.log_q.put("Launching the STSuite installer — follow its steps "
                               "(pick Steam; it installs BepInEx + STSuite for you).")
                os.startfile(dest)  # noqa: S606 - official STSuite installer, user-clicked
            except Exception as e:
                self.log_q.put(f"STSuite install failed: {e}")
            finally:
                self.after(0, self._install_done)

        threading.Thread(target=worker, daemon=True).start()

    def _install_done(self):
        self.installing = False
        self.progress.stop()
        self.stsuite_btn.configure(state="normal", bg=PRIMARY, fg=FG)

    # ---------- conversion ----------
    def start(self):
        if self.running:
            return
        out = self.library_path()
        if not out:
            self.status.set("Choose where to save the songs first.")
            return
        pro_arg = self._parts_arg(self.pro_vars)
        tap_arg = self._parts_arg(self.tap_vars)
        if pro_arg == "none" and tap_arg == "none":
            self.status.set("Tick at least one entry type first.")
            return

        base = resource_dir()
        blurl = base / "blurlconvert.exe"
        if not blurl.exists():
            blurl = Path(__file__).resolve().parent / "blurlconvert.exe"
        if not blurl.exists():
            self.status.set("blurlconvert.exe not found next to the app — cannot run.")
            return
        # Bundled tools first on PATH so the converter finds ffmpeg (and
        # blurlconvert finds its own neighbour ffmpeg).
        os.environ["PATH"] = str(base) + os.pathsep + os.environ.get("PATH", "")

        self.running = True
        self.run_btn.configure(state="disabled", bg=MUTED_BG, fg=MUTED)
        self.progress.start(12)
        self.status.set("Running… this can take a while on a big update.")
        self.log_line(f"— Starting: out={out}  pro={pro_arg}  tap={tap_arg} —")

        def worker():
            old_out, old_err = sys.stdout, sys.stderr
            writer = LogWriter(self.log_q)
            sys.stdout = writer
            sys.stderr = writer
            try:
                import panfestival_lib

                sys.argv = [
                    "panfestival.py",
                    "--blurl-exe", str(blurl),
                    "--out", out,
                    "--stsuite",
                    "--pro", pro_arg,
                    "--tap", tap_arg,
                ]
                panfestival_lib.main()
                self.log_q.put("— Done —")
            except SystemExit as e:
                self.log_q.put(f"— Exited ({e.code}) —")
            except Exception as e:  # keep the GUI alive on any failure
                self.log_q.put(f"— ERROR: {e} —")
            finally:
                sys.stdout, sys.stderr = old_out, old_err
                self.after(0, self.finished)

        threading.Thread(target=worker, daemon=True).start()

    def finished(self):
        self.running = False
        self.progress.stop()
        self.run_btn.configure(state="normal", bg=ACCENT, fg=ACCENT_TEXT)
        self.status.set("Finished. You can close this window.")


if __name__ == "__main__":
    App().mainloop()
