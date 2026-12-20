"""Broker statement converters to the standard Chavanni statement JSON."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from chavanni_ext.converters.groww import convert_groww
from chavanni_ext.converters.zerodha import convert_zerodha

Converter = Callable[[bytes, str], dict[str, Any]]

CONVERTERS: dict[str, Converter] = {
    "zerodha": convert_zerodha,
    "groww": convert_groww,
}


def convert_file(
    source: str, path: str | Path, *, account_id: str | None = None
) -> dict[str, Any]:
    """Read a file and convert it with one of the named converters."""
    key = source.strip().lower()
    if key not in CONVERTERS:
        raise ValueError(f"Unknown converter '{source}'. Use: {', '.join(sorted(CONVERTERS))}.")
    path = Path(path)
    if key == "groww" and account_id:
        return convert_groww(path.read_bytes(), path.name, account_id=account_id)
    return CONVERTERS[key](path.read_bytes(), path.name)


__all__ = ["CONVERTERS", "convert_file", "convert_groww", "convert_zerodha"]
