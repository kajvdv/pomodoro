#!/usr/bin/env python3
"""
Pomodoro timer — single-file Tkinter app.

Features
- Work / short break / long break phases (long break every N pomodoros)
- Start / Pause, Reset, Skip
- Circular progress ring with countdown
- Adjustable durations and cycle length (applied on reset or next phase)
- Completed-pomodoro counter, window-title countdown, bell + bring-to-front on phase end
- Keyboard: Space = start/pause, R = reset, S = skip

Run:  python pomodoro.py
"""

import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk


def play_chime(root: tk.Misc) -> None:
    """Play an audible chime without blocking the UI. Falls back to Tk's bell."""

    def worker():
        try:
            if sys.platform == "win32":
                import winsound
                # Three rising tones through the speakers (independent of system sound scheme)
                for freq in (660, 880, 1100):
                    winsound.Beep(freq, 220)
                return
            if sys.platform == "darwin":
                subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"], check=False)
                return
            for cmd in (["paplay", "/usr/share/sounds/freedesktop/stereo/complete.oga"],
                        ["canberra-gtk-play", "-i", "complete"]):
                if shutil.which(cmd[0]):
                    subprocess.run(cmd, check=False,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return
        except Exception:
            pass
        root.after(0, root.bell)

    threading.Thread(target=worker, daemon=True).start()

WORK, SHORT, LONG = "work", "short", "long"

PHASE_LABEL = {WORK: "Focus", SHORT: "Short break", LONG: "Long break"}
PHASE_COLOR = {WORK: "#e5534b", SHORT: "#3fb950", LONG: "#4493f8"}

BG = "#1e1f24"
FG = "#e6e6e6"
MUTED = "#8b8d98"
TRACK = "#30323a"


class PomodoroApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("Pomodoro")
        root.configure(bg=BG)
        root.resizable(False, False)

        # Settings (minutes / count)
        self.work_min = tk.IntVar(value=25)
        self.short_min = tk.IntVar(value=5)
        self.long_min = tk.IntVar(value=15)
        self.cycle_len = tk.IntVar(value=4)

        # State
        self.phase = WORK
        self.completed = 0          # finished work sessions
        self.running = False
        self.total = self._phase_seconds(WORK)
        self.remaining = float(self.total)
        self._end_time = None       # monotonic deadline while running
        self._after_id = None

        self._build_ui()
        self._bind_keys()
        self._render()

    # ---------- UI ----------
    def _build_ui(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TButton", padding=(14, 6), font=("Segoe UI", 10))
        style.configure("TLabel", background=BG, foreground=FG)
        style.configure("Muted.TLabel", background=BG, foreground=MUTED, font=("Segoe UI", 9))
        style.configure("TFrame", background=BG)

        outer = ttk.Frame(self.root, padding=20)
        outer.pack()

        self.phase_lbl = tk.Label(outer, text="", bg=BG, fg=FG, font=("Segoe UI", 16, "bold"))
        self.phase_lbl.pack()

        self.size = 260
        self.canvas = tk.Canvas(outer, width=self.size, height=self.size,
                                bg=BG, highlightthickness=0)
        self.canvas.pack(pady=12)
        pad, w = 14, 12
        box = (pad, pad, self.size - pad, self.size - pad)
        self.canvas.create_oval(*box, outline=TRACK, width=w)
        self.arc = self.canvas.create_arc(*box, start=90, extent=0, style="arc",
                                          outline=PHASE_COLOR[WORK], width=w)
        self.time_txt = self.canvas.create_text(self.size / 2, self.size / 2 - 6, text="",
                                                fill=FG, font=("Segoe UI", 40, "bold"))
        self.count_txt = self.canvas.create_text(self.size / 2, self.size / 2 + 38, text="",
                                                 fill=MUTED, font=("Segoe UI", 10))

        btns = ttk.Frame(outer)
        btns.pack(pady=(0, 14))
        self.start_btn = ttk.Button(btns, text="Start", command=self.toggle, width=8)
        self.start_btn.grid(row=0, column=0, padx=4)
        ttk.Button(btns, text="Reset", command=self.reset, width=8).grid(row=0, column=1, padx=4)
        ttk.Button(btns, text="Skip", command=self.skip, width=8).grid(row=0, column=2, padx=4)

        settings = ttk.Frame(outer)
        settings.pack()
        fields = [("Focus (min)", self.work_min, 1, 180),
                  ("Short (min)", self.short_min, 1, 60),
                  ("Long (min)", self.long_min, 1, 120),
                  ("Long every", self.cycle_len, 1, 12)]
        for col, (label, var, lo, hi) in enumerate(fields):
            ttk.Label(settings, text=label, style="Muted.TLabel").grid(row=0, column=col, padx=6)
            sb = ttk.Spinbox(settings, from_=lo, to=hi, textvariable=var, width=5,
                             justify="center", command=self._settings_changed)
            sb.grid(row=1, column=col, padx=6, pady=(2, 0))
            sb.bind("<FocusOut>", lambda e: self._settings_changed())
            sb.bind("<Return>", lambda e: self._settings_changed())

        ttk.Label(outer, text="Space: start/pause   R: reset   S: skip",
                  style="Muted.TLabel").pack(pady=(14, 0))

    def _bind_keys(self):
        # Ignore shortcuts while typing in a spinbox
        def guard(fn):
            def handler(event):
                if isinstance(event.widget, (tk.Entry, ttk.Entry, ttk.Spinbox)):
                    return
                fn()
                return "break"
            return handler
        self.root.bind("<space>", guard(self.toggle))
        self.root.bind("<KeyPress-r>", guard(self.reset))
        self.root.bind("<KeyPress-s>", guard(self.skip))

    # ---------- Helpers ----------
    @staticmethod
    def _safe_int(var: tk.IntVar, default: int) -> int:
        try:
            return max(1, int(var.get()))
        except (tk.TclError, ValueError):
            var.set(default)
            return default

    def _phase_seconds(self, phase: str) -> int:
        minutes = {WORK: self._safe_int(self.work_min, 25),
                   SHORT: self._safe_int(self.short_min, 5),
                   LONG: self._safe_int(self.long_min, 15)}[phase]
        return minutes * 60

    def _settings_changed(self):
        # If the current phase hasn't started yet, apply the new length immediately.
        if not self.running and self.remaining == self.total:
            self.total = self._phase_seconds(self.phase)
            self.remaining = float(self.total)
            self._render()

    # ---------- Controls ----------
    def toggle(self):
        if self.running:
            self._pause()
        else:
            self._start()

    def _start(self):
        self.running = True
        self._end_time = time.monotonic() + self.remaining
        self.start_btn.config(text="Pause")
        self._tick()

    def _pause(self):
        self.running = False
        if self._end_time is not None:
            self.remaining = max(0.0, self._end_time - time.monotonic())
        self._cancel_tick()
        self.start_btn.config(text="Start")
        self._render()

    def reset(self):
        """Reset the current phase to its full length (stopped)."""
        self._cancel_tick()
        self.running = False
        self.total = self._phase_seconds(self.phase)
        self.remaining = float(self.total)
        self.start_btn.config(text="Start")
        self._render()

    def skip(self):
        """Jump to the next phase without counting the current one."""
        self._advance(count_work=False, autostart=False)

    # ---------- Timer loop ----------
    def _cancel_tick(self):
        if self._after_id is not None:
            self.root.after_cancel(self._after_id)
            self._after_id = None

    def _tick(self):
        self.remaining = max(0.0, self._end_time - time.monotonic())
        self._render()
        if self.remaining <= 0:
            self._phase_finished()
            return
        self._after_id = self.root.after(200, self._tick)

    def _phase_finished(self):
        self._notify()
        self._advance(count_work=True, autostart=False)

    def _advance(self, count_work: bool, autostart: bool):
        self._cancel_tick()
        self.running = False
        if self.phase == WORK:
            if count_work:
                self.completed += 1
            cycle = self._safe_int(self.cycle_len, 4)
            done = self.completed if count_work else self.completed + 1
            self.phase = LONG if done % cycle == 0 else SHORT
        else:
            self.phase = WORK
        self.total = self._phase_seconds(self.phase)
        self.remaining = float(self.total)
        self.start_btn.config(text="Start")
        self._render()
        if autostart:
            self._start()

    def _notify(self):
        play_chime(self.root)
        # Bring window to front briefly so the end of a phase isn't missed
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(1500, lambda: self.root.attributes("-topmost", False))
        except tk.TclError:
            pass

    # ---------- Rendering ----------
    def _render(self):
        secs = int(self.remaining + 0.999)  # round up so it shows 00:01 until truly done
        mm, ss = divmod(secs, 60)
        stamp = f"{mm:02d}:{ss:02d}"
        color = PHASE_COLOR[self.phase]

        frac = (self.remaining / self.total) if self.total else 0
        self.canvas.itemconfig(self.arc, extent=-360 * frac if frac < 1 else -359.99,
                               outline=color)
        self.canvas.itemconfig(self.time_txt, text=stamp)
        cycle = self._safe_int(self.cycle_len, 4)
        in_cycle = self.completed % cycle
        dots = "●" * in_cycle + "○" * (cycle - in_cycle)
        self.canvas.itemconfig(self.count_txt, text=f"{dots}   total {self.completed}")

        self.phase_lbl.config(text=PHASE_LABEL[self.phase], fg=color)
        state = "" if self.running else " (paused)" if self.remaining < self.total else ""
        self.root.title(f"{stamp} · {PHASE_LABEL[self.phase]}{state}")


def main():
    root = tk.Tk()
    PomodoroApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()