"""Copper to gold text."""

from __future__ import annotations


def gold(copper) -> str:
    if copper is None:
        return "-"
    copper = int(copper)
    sign = "-" if copper < 0 else ""
    copper = abs(copper)
    g, rest = divmod(copper, 10000)
    s, c = divmod(rest, 100)
    if g:
        return f"{sign}{g:,}g {s:02d}s"
    if s:
        return f"{sign}{s}s {c:02d}c"
    return f"{sign}{c}c"
