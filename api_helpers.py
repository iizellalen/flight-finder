"""Tiny parsing helpers for forms (blank = unknown, never zero)."""
from __future__ import annotations

from typing import Optional


def parse_number(text, integer: bool = False) -> Optional[float]:
    """'' -> None (unknown). '12,5' -> 12.5. Raises ValueError with a friendly message on garbage or negative numbers."""
    t = (text or "").strip().replace(",", ".").replace("€", "")
    if not t:
        return None
    try:
        v = float(t)
    except ValueError:
        raise ValueError(f"'{text}' is not a number.")
    if v < 0:
        raise ValueError("Amounts cannot be negative.")
    return int(v) if integer else v
