"""The desktop voice display follows the amplitude of outgoing audio."""

import math
import time
import tkinter as tk

import numpy as np


FRAME_SECONDS = 0.04


def audio_levels(samples, sample_rate):
    """Convert signed 16-bit output into one LED level per 40 ms of sound."""
    if not len(samples):
        return np.empty(0, dtype=np.uint8)
    # Average channel power so a stereo signal cannot cancel itself out.
    signal = samples.astype(np.float32) / 32768
    power = np.square(signal)
    if power.ndim == 2:
        power = power.mean(axis=1)
    block = max(1, round(sample_rate * FRAME_SECONDS))
    padded = np.pad(power, (0, (-len(power)) % block))
    decibels = 10 * np.log10(np.maximum(padded.reshape(-1, block).mean(axis=1), 1e-10))
    return np.rint(np.clip((decibels + 50) / 38, 0, 1) * 6).astype(np.uint8)


class VoiceDisplay(tk.Canvas):
    def __init__(self, parent, animate=True):
        super().__init__(parent, width=240, height=68, bg="#071018", highlightthickness=0)
        self.animate = animate
        self.levels = ()
        self.started = 0
        self.timer = None
        self.cells = []
        self.last_level = None
        self.indicator = None
        self.bind("<Configure>", self._draw)
        self.bind("<Map>", self._tick)
        self.bind("<Unmap>", self._cancel)
        self.bind("<Destroy>", self._cancel)

    def _draw(self, event):
        self.delete("all")
        self.cells = []
        self.last_level = None
        width = event.width
        self.create_rectangle(1, 8, width - 2, 60, fill="#12191e", outline="#3a4853")
        self.create_rectangle(6, 13, 83, 55, fill="#070809", outline="#30343a")
        for column in range(3):
            x = 14 + column * 22
            for row in range(11):
                y = 14 + row * 3.7
                cell = self.create_rectangle(x, y, x + 18, y + 2.4, outline="", fill="#38171a")
                depth = abs(row - 5) + (2 if column != 1 else 0)
                self.cells.append((cell, depth))
        self.create_text(96, 23, anchor="w", text="VOICE MODULATOR",
                         font=("Consolas", 10, "bold"), fill="#dbb477")
        self.indicator = self.create_text(96, 44, anchor="w", font=("Consolas", 10),
                                          text="STANDBY", fill="#9aa8ae")
        self._paint()

    def follow(self, levels=(), started=0):
        self._cancel()
        self.levels = levels
        self.started = started
        self.last_level = None
        self._tick()

    def _paint(self):
        active = bool(len(self.levels))
        level = 0
        if active:
            position = math.floor((time.monotonic() - self.started) / FRAME_SECONDS)
            if 0 <= position < len(self.levels):
                level = int(self.levels[position]) if self.animate else 4
        if self.last_level == (active, level):
            return
        self.last_level = (active, level)
        for cell, depth in self.cells:
            self.itemconfigure(cell, fill="#ff4b42" if depth < level else "#38171a")
        if self.indicator:
            self.itemconfigure(self.indicator, text="SPEAKING" if active else "STANDBY",
                               fill="#ff9c79" if active else "#9aa8ae")

    def _tick(self, _event=None):
        self._cancel()
        if self.winfo_ismapped():
            self._paint()
            if len(self.levels) and self.animate:
                self.timer = self.after(round(FRAME_SECONDS * 1000), self._tick)

    def _cancel(self, _event=None):
        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None
