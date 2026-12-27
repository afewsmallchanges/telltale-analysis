# src/telltale/core/loop.py
# Loop playback: playing between a start and an end point over and over.
#
# Both points are moments on the scene's master clock (exact Fractions, like
# the timer's zero in timer.py), so a loop stays on the same moment in split
# view, whichever clip is selected. The end point is included: playback
# shows the end frame, then jumps back to the start.
#
# Saved with the scene as {"start": "12/5", "end": "37/5", "on": true}.

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Optional


@dataclass
class Loop:
    start: Fraction
    end: Fraction
    on: bool = True

    def to_dict(self) -> dict:
        return {"start": str(self.start), "end": str(self.end), "on": bool(self.on)}

    def contains(self, t: Fraction) -> bool:
        return self.start <= t <= self.end


def parse(data) -> Optional[Loop]:
    # A saved loop, or None if missing or unusable.
    if not isinstance(data, dict):
        return None
    try:
        start, end = Fraction(str(data["start"])), Fraction(str(data["end"]))
    except (KeyError, ValueError, ZeroDivisionError):
        return None
    if end <= start:
        return None
    return Loop(start, end, bool(data.get("on", True)))


def whole(lo: Fraction, hi: Fraction) -> Optional[Loop]:
    # A loop over everything (lo..hi: where the clips start and end).
    return Loop(Fraction(lo), Fraction(hi)) if hi > lo else None


def set_start(loop: Optional[Loop], t: Fraction, lo: Fraction, hi: Fraction) -> Optional[Loop]:
    # Start the loop at t, keeping its end if that's still after t (otherwise
    # it ends where the clips end). None if t is at the very end. Turns it on.
    end = loop.end if loop is not None and loop.end > t else Fraction(hi)
    return Loop(Fraction(t), end) if end > t else None


def set_end(loop: Optional[Loop], t: Fraction, lo: Fraction, hi: Fraction) -> Optional[Loop]:
    # End the loop at t, keeping its start if that's still before t
    # (otherwise it starts where the clips start). Turns it on.
    start = loop.start if loop is not None and loop.start < t else Fraction(lo)
    return Loop(start, Fraction(t)) if t > start else None


def move_start(loop: Loop, t: Fraction, gap: Fraction) -> Loop:
    # Drag the start to t, staying at least `gap` (one frame) before the end.
    return Loop(min(Fraction(t), loop.end - gap), loop.end, loop.on)


def move_end(loop: Loop, t: Fraction, gap: Fraction) -> Loop:
    # Drag the end to t, staying at least `gap` after the start.
    return Loop(loop.start, max(Fraction(t), loop.start + gap), loop.on)


def play_from(loop: Optional[Loop], now: Fraction) -> Fraction:
    # Where Play starts: outside an active loop, at its start.
    if loop is not None and loop.on and not loop.contains(now):
        return loop.start
    return now


def wraps(loop: Optional[Loop], now: Fraction, at_clips_end: bool) -> bool:
    # During playback: has the loop's end been reached (or the clips ended
    # before it), so the next frame is the loop's start?
    return loop is not None and loop.on and (now >= loop.end or at_clips_end)
