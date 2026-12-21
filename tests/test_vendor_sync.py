from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_vendored_plugin_sdk_and_converters_match_canonical_sources() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "sync_vendor.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    assert "up to date" in result.stdout


def test_sync_vendor_discovers_new_plugin_and_detects_stale_copies(tmp_path) -> None:
    import importlib.util

    script = ROOT / "scripts" / "sync_vendor.py"
    spec = importlib.util.spec_from_file_location("sync_vendor", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    canonical = tmp_path / "src" / "chavanni_ext"
    canonical.mkdir(parents=True)
    (canonical / "client.py").write_text("VALUE = 1\n", encoding="utf-8")
    plugin = tmp_path / "extensions" / "demo"
    (plugin / "src" / "demo").mkdir(parents=True)
    (plugin / "src" / "demo" / "__init__.py").write_text(
        "from chavanni_ext.client import VALUE  # trailing comment\n"
        "import chavanni_ext  # bare import should also be detected\n", encoding="utf-8"
    )
    errors = module.check(tmp_path)
    assert any("vendor/chavanni_ext/client.py: missing" in error for error in errors), errors
    assert module.sync(tmp_path) >= 1
    assert module.check(tmp_path) == []
    assert (plugin / "vendor" / "chavanni_ext" / "client.py").read_text() == "VALUE = 1\n"
    (canonical / "client.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert any("stale" in error for error in module.check(tmp_path))
    module.sync(tmp_path)
    assert module.check(tmp_path) == []
