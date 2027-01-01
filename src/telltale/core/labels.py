# src/telltale/core/labels.py
# Tags and details, for finding clips without having to watch them.
#
#   tag      a word or phrase: "tacking", "bottom mark"
#   detail   something with a value: "Wind strength" = "15 kts". Which details
#            there are is set up in File → Settings → Library (see Detail).
#
# A detail's value is saved as text with its unit, so it stays right if the
# detail is set to another unit later, and a search can compare them.

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from functools import lru_cache
from math import inf

from .record import from_known

KINDS = {"speed": "Speed", "distance": "Distance", "temperature": "Temperature",
         "custom": "Custom (any text)"}

# For each kind: unit -> (scale, offset) to the kind's first unit
UNITS = {
    "speed": {"kts": (1, 0), "km/h": (1 / 1.852, 0), "m/s": (3.6 / 1.852, 0),
              "mph": (1.609344 / 1.852, 0)},
    "distance": {"m": (1, 0), "km": (1000, 0), "NM": (1852, 0), "ft": (0.3048, 0)},
    "temperature": {"°C": (1, 0), "°F": (5 / 9, -160 / 9)},
}
OTHER_SPELLINGS = {"kt": "kts", "kn": "kts", "knot": "kts", "knots": "kts", "kmh": "km/h",
                   "kph": "km/h", "c": "°C", "f": "°F"}

# As typed, in lower case -> (kind, unit)
_UNITS = {unit.casefold(): (kind, unit) for kind, units in UNITS.items() for unit in units}
_UNITS |= {typed: _UNITS[unit.casefold()] for typed, unit in OTHER_SPELLINGS.items()}
_NUMBER = r"(-?\d+(?:\.\d+)?)"
_NUMBERS = rf"{_NUMBER}(?:\s*(?:-|–|to)\s*{_NUMBER})?"
# "15kts", "12-18 kts", ">20 kts"
_QUANTITY = re.compile(
    rf"(?<![0-9a-z.])([<>]?)\s*{_NUMBERS}\s*"
    rf"({'|'.join(map(re.escape, sorted(_UNITS, key=len, reverse=True)))})(?![0-9a-z/])")


@dataclass
class Detail:
    name: str                # "Wind strength"
    kind: str = "speed"      # one of KINDS
    unit: str = "kts"        # the unit added to a number typed without one ("" for custom)

    def tidy(self, text: str) -> str:
        # A value as it's saved: "15" -> "15 kts". Raises ValueError if it
        # isn't a number (or range) of this kind.
        text = " ".join(text.split())
        if not text or self.kind == "custom":
            return text
        typed = text.casefold()
        m = _QUANTITY.fullmatch(typed + self.unit.casefold() if re.fullmatch(_NUMBERS, typed) else typed)
        if not m or m[1] or _UNITS[m[4]][0] != self.kind:
            raise ValueError(f"{self.name}: “{text}” isn't a {self.kind}. Type a number or a "
                             f"range, such as 15 or 12-18 (in {self.unit}).")
        return f"{m[2]}{'-' + m[3] if m[3] else ''} {_UNITS[m[4]][1]}"


def load_details(text: str) -> list[Detail]:
    # Details as kept in the settings (see dump_details).
    return [from_known(Detail, d) for d in json.loads(text)]


def dump_details(details: list[Detail]) -> str:
    return json.dumps([asdict(d) for d in details])


def matches(search: str, text: str) -> bool:
    # Whether `text` (a clip's name, tags and details) has every word of
    # `search`, and every quantity: "15kts" finds 15 kts in any speed detail,
    # a range that includes it, or the same speed in another unit.
    wanted, words = _read(search, typed=True)
    has, text = _read(text)
    return (all(w in text for w in words.split())
            and all(any(kind == k and low <= h and lo <= high for k, lo, h in has)
                    for kind, low, high in wanted))


@lru_cache(4096)
def _read(text: str, typed: bool = False) -> tuple[list[tuple[str, float, float]], str]:
    # The quantities in `text` as (kind, lowest, highest), and the text: in
    # what was `typed` to search for, the part that's left without them.
    text = text.casefold()
    found = []
    for op, first, last, unit in _QUANTITY.findall(text):
        kind, unit = _UNITS[unit]
        scale, offset = UNITS[kind][unit]
        low, high = sorted((float(first), float(last or first)))
        if op == ">":
            high = inf
        elif op == "<":
            low = -inf
        elif typed and not last:  # as exact as it was typed: 15 is 14.5 to 15.5
            half = 0.5 / 10 ** len(first.partition(".")[2])
            low, high = low - half, high + half
        found.append((kind, low * scale + offset, high * scale + offset))
    if typed:
        return found, _QUANTITY.sub(" ", text)
    # No space before a unit, so a half-typed "15k" already finds "15 kts".
    return found, re.sub(r"(\d)\s+(?=[a-z°])", r"\1", text)
