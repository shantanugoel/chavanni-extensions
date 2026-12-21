from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _files(base: Path) -> dict[str, bytes]:
    return {
        p.relative_to(base).as_posix(): p.read_bytes()
        for p in sorted(base.rglob("*.py"))
        if "__pycache__" not in p.parts
    }


def test_vendored_plugin_sdk_and_converters_match_canonical_sources() -> None:
    sdk = ROOT / "src" / "chavanni_ext"
    expected = {
        name: (sdk / name).read_bytes() for name in ("__init__.py", "client.py")
    }
    for plugin in ("mail_fetcher", "corp_actions", "push"):
        vendor = ROOT / "extensions" / plugin / "vendor" / "chavanni_ext"
        assert _files(vendor) == expected, f"{plugin} vendor SDK is stale"
    converters = ROOT / "extensions" / "converters" / "src" / "chavanni_ext_converters"
    expected_converters = {
        p.relative_to(converters).as_posix(): p.read_bytes()
        for p in sorted(converters.rglob("*.py"))
        if "__pycache__" not in p.parts
    }
    push_vendor = ROOT / "extensions" / "push" / "vendor" / "chavanni_ext_converters"
    assert _files(push_vendor) == expected_converters
