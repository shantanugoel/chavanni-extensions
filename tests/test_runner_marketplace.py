from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from chavanni_runner import marketplace as mkt
from chavanni_runner.store import RunnerError, RunnerStore


def _write_custom_marketplace(root: Path, *, plugin_id="demo-ext", version="0.1.0", extra_meta=None, extra_manifest=""):
    plugin = root / "extensions" / "demo"
    plugin.mkdir(parents=True, exist_ok=True)
    (root / "chavanni-marketplace.json").write_text(
        json.dumps(
            {
                "schema": "chavanni-marketplace/1",
                "id": "demo-market",
                "name": "Demo market",
                "plugins": [
                    {
                        "id": plugin_id,
                        "name": "Demo extension",
                        "version": version,
                        "description": "demo plugin",
                        "path": "extensions/demo",
                    }
                ],
            }
        )
    )
    (plugin / "chavanni-extension.toml").write_text(
        f'id = "{plugin_id}"\nversion = "{version}"\ncontract = "chavanni/1"\n{extra_manifest}'
    )
    meta = {
        "schema": "chavanni-runner-plugin/1",
        "mode": "service",
        "command": ["python3", "plugin.py", "--listen"],
        "env": ["DEMO_TOKEN"],
    }
    if extra_meta:
        meta.update(extra_meta)
    (plugin / "runner.json").write_text(json.dumps(meta))
    (plugin / "plugin.py").write_text("print('demo')\n")
    return plugin


def _store(tmp_path: Path) -> RunnerStore:
    return RunnerStore(tmp_path / "home")


def test_store_is_private_and_bundled_plugins_install_and_uninstall(tmp_path: Path):
    store = _store(tmp_path)
    assert stat.S_IMODE(store.home.stat().st_mode) == 0o700
    markets = mkt.list_marketplaces(store)
    assert markets[0]["name"] == "bundled" and markets[0]["plugin_count"] == 4
    plugins = {p["id"]: p for p in mkt.list_plugins(store)}
    assert set(plugins) == {"mail-fetcher", "corp-action-proposer", "push-cli", "converters"}
    mail = plugins["mail-fetcher"]
    assert mail["bundled"] and mail["mode"] == "service" and not mail["installed"]
    rec = mkt.install_plugin(store, "mail-fetcher")
    assert rec["bundled"] and rec["command"] == ["chavanni-mail", "--listen"]
    snap = store.home / rec["path"]
    assert snap.is_dir() and stat.S_IMODE(snap.stat().st_mode) & 0o077 == 0
    assert 0o600 == stat.S_IMODE(store.state_path.stat().st_mode)
    assert [p["id"] for p in mkt.installed_plugins(store)] == ["mail-fetcher"]
    # Install is idempotent for the same snapshot.
    assert mkt.install_plugin(store, "mail-fetcher")["digest"] == rec["digest"]
    # Uninstall is blocked while an instance references it.
    with store.transaction() as state:
        state["instances"].append({"id": "mail-1", "plugin_id": "mail-fetcher"})
    with pytest.raises(RunnerError, match="used by instance"):
        mkt.uninstall_plugin(store, "mail-fetcher")
    with store.transaction() as state:
        state["instances"] = []
    mkt.uninstall_plugin(store, "mail-fetcher")
    assert mkt.installed_plugins(store) == []


def test_custom_marketplace_add_install_update_remove_and_trust(tmp_path: Path):
    store = _store(tmp_path)
    source = tmp_path / "source-market"
    plugin_dir = _write_custom_marketplace(source)
    # Adding custom marketplace validates metadata but execution requires explicit trust.
    rec = mkt.add_marketplace(store, "demo", str(source))
    assert rec["kind"] == "path"
    listing = {p["id"]: p for p in mkt.list_plugins(store) if p["id"] == "demo-ext"}
    assert listing["demo-ext"]["marketplace"] == "demo" and not listing["demo-ext"]["bundled"]
    with pytest.raises(RunnerError, match="trust"):
        mkt.install_plugin(store, "demo-ext")
    installed = mkt.install_plugin(store, "demo-ext", trust_external=True)
    assert installed["version"] == "0.1.0" and installed["command"] == ["python3", "plugin.py", "--listen"]
    old_path = store.home / installed["path"]
    assert old_path.is_dir()
    # Updating source marketplace does not change the installed snapshot until explicit upgrade.
    (plugin_dir / "plugin.py").write_text("print('changed')\n")
    (plugin_dir / "chavanni-extension.toml").write_text(
        'id = "demo-ext"\nversion = "0.2.0"\ncontract = "chavanni/1"\n'
    )
    meta = json.loads((plugin_dir / "runner.json").read_text())
    (plugin_dir / "runner.json").write_text(json.dumps(meta))
    # Marketplace index entry version must match manifest.
    idx = json.loads((source / "chavanni-marketplace.json").read_text())
    idx["plugins"][0]["version"] = "0.2.0"
    (source / "chavanni-marketplace.json").write_text(json.dumps(idx))
    mkt.update_marketplace(store, "demo")
    listing = {p["id"]: p for p in mkt.list_plugins(store) if p["id"] == "demo-ext"}
    assert listing["demo-ext"]["version"] == "0.2.0"
    assert listing["demo-ext"]["installed_version"] == "0.1.0"
    assert listing["demo-ext"]["upgrade_available"] is True
    assert old_path.is_dir() and "changed" not in (old_path / "plugin.py").read_text()
    with pytest.raises(RunnerError, match="already installed"):
        mkt.install_plugin(store, "demo-ext", trust_external=True)
    upgraded = mkt.install_plugin(store, "demo-ext", trust_external=True, upgrade=True)
    assert upgraded["version"] == "0.2.0" and upgraded["digest"] != installed["digest"]
    assert "changed" in (store.home / upgraded["path"] / "plugin.py").read_text()
    with pytest.raises(RunnerError, match="Uninstall plugins"):
        mkt.remove_marketplace(store, "demo")
    mkt.uninstall_plugin(store, "demo-ext")
    mkt.remove_marketplace(store, "demo")
    assert [m["name"] for m in mkt.list_marketplaces(store)] == ["bundled"]


def test_marketplace_validation_rejects_bad_metadata_paths_and_symlinks(tmp_path: Path):
    store = _store(tmp_path)
    source = tmp_path / "bad-market"
    _write_custom_marketplace(source)
    # Running git/source path must be a directory, not a symlink.
    link = tmp_path / "link-market"
    link.symlink_to(source)
    with pytest.raises(RunnerError, match="symbolic link"):
        mkt.add_marketplace(store, "sneaky", str(link))
    # Path traversal in marketplace index.
    idx = json.loads((source / "chavanni-marketplace.json").read_text())
    idx["plugins"][0]["path"] = "../outside"
    (source / "chavanni-marketplace.json").write_text(json.dumps(idx))
    with pytest.raises(RunnerError, match="escapes|relative"):
        mkt.add_marketplace(store, "escape", str(source))
    # Symlink inside plugin folder.
    _write_custom_marketplace(source)
    plugin = source / "extensions" / "demo"
    (plugin / "link.py").symlink_to("/etc/hosts")
    with pytest.raises(RunnerError, match="symbolic link"):
        mkt.add_marketplace(store, "linkinside", str(source))
    # Array runner metadata is rejected, not crashed on.
    _write_custom_marketplace(source)
    (plugin / "link.py").unlink()
    (plugin / "runner.json").write_text("[]")
    with pytest.raises(RunnerError, match="object|schema"):
        mkt.add_marketplace(store, "arrayrunner", str(source))
    # Reserved/dangerous env names and unknown schema rejected.
    _write_custom_marketplace(source, extra_meta={"env": ["PATH"]})
    with pytest.raises(RunnerError, match="environment variable"):
        mkt.add_marketplace(store, "badenv", str(source))
    _write_custom_marketplace(source, extra_meta={"schema": "other"})
    with pytest.raises(RunnerError, match="schema"):
        mkt.add_marketplace(store, "badschema", str(source))
    # Tool plugin needs usage.
    _write_custom_marketplace(source, extra_meta={"mode": "tool"})
    with pytest.raises(RunnerError, match="usage"):
        mkt.add_marketplace(store, "nousage", str(source))
    # Duplicate plugin id against bundled marketplace is rejected.
    _write_custom_marketplace(source, plugin_id="mail-fetcher")
    with pytest.raises(RunnerError, match="already provided|provided by"):
        mkt.add_marketplace(store, "dupe", str(source))
    # Malformed marketplace JSON gives a clear error.
    (source / "chavanni-marketplace.json").write_text("{bad")
    with pytest.raises(RunnerError, match="invalid"):
        mkt.add_marketplace(store, "badjson", str(source))


def test_failed_state_save_never_loses_installed_snapshot_or_rolls_back_update(tmp_path: Path, monkeypatch):
    store = _store(tmp_path)
    # Failed first install should not leave state referencing an orphan.
    original_save = store._save_locked

    def fail_save(state):
        raise OSError("disk full")

    monkeypatch.setattr(store, "_save_locked", fail_save)
    with pytest.raises(OSError):
        mkt.install_plugin(store, "mail-fetcher")
    monkeypatch.setattr(store, "_save_locked", original_save)
    assert mkt.installed_plugins(store) == []
    rec = mkt.install_plugin(store, "mail-fetcher")
    snap = store.home / rec["path"]
    assert snap.is_dir()
    # Failed uninstall save leaves both state and snapshot.
    monkeypatch.setattr(store, "_save_locked", fail_save)
    with pytest.raises(OSError):
        mkt.uninstall_plugin(store, "mail-fetcher")
    monkeypatch.setattr(store, "_save_locked", original_save)
    assert snap.is_dir() and mkt.installed_plugins(store)[0]["id"] == "mail-fetcher"
    # Failed upgrade save leaves the previous snapshot intact and registered.
    source = tmp_path / "upd"
    plugin = _write_custom_marketplace(source)
    mkt.add_marketplace(store, "upd", str(source))
    old_installed = mkt.install_plugin(store, "demo-ext", trust_external=True)
    old_snap = store.home / old_installed["path"]
    (plugin / "chavanni-extension.toml").write_text(
        'id = "demo-ext"\nversion = "0.2.0"\ncontract = "chavanni/1"\n'
    )
    idx = json.loads((source / "chavanni-marketplace.json").read_text())
    idx["plugins"][0]["version"] = "0.2.0"
    (source / "chavanni-marketplace.json").write_text(json.dumps(idx))
    mkt.update_marketplace(store, "upd")
    monkeypatch.setattr(store, "_save_locked", fail_save)
    with pytest.raises(OSError):
        mkt.install_plugin(store, "demo-ext", trust_external=True, upgrade=True)
    monkeypatch.setattr(store, "_save_locked", original_save)
    assert old_snap.is_dir()
    assert mkt.installed_plugins(store)[-1]["version"] == "0.1.0"
    # Failed marketplace update save restores the previous snapshot.
    (plugin / "chavanni-extension.toml").write_text(
        'id = "demo-ext"\nversion = "0.3.0"\ncontract = "chavanni/1"\n'
    )
    idx["plugins"][0]["version"] = "0.3.0"
    (source / "chavanni-marketplace.json").write_text(json.dumps(idx))
    monkeypatch.setattr(store, "_save_locked", fail_save)
    with pytest.raises(OSError):
        mkt.update_marketplace(store, "upd")
    monkeypatch.setattr(store, "_save_locked", original_save)
    listing = {p["id"]: p for p in mkt.list_plugins(store)}
    assert listing["demo-ext"]["version"] == "0.2.0"

def test_installed_ids_are_reserved_and_relative_source_is_persisted_absolute(tmp_path: Path, monkeypatch):
    store = _store(tmp_path)
    source_a = tmp_path / "market-a"
    plugin = _write_custom_marketplace(source_a, plugin_id="held-ext")
    monkeypatch.chdir(tmp_path)
    rec = mkt.add_marketplace(store, "market-a", "market-a")
    assert rec["source"] == str(source_a.resolve())
    mkt.install_plugin(store, "held-ext", trust_external=True)
    # Update market A to list a different plugin while held-ext remains installed from A.
    other = source_a / "extensions" / "other"
    other.mkdir(parents=True)
    (other / "chavanni-extension.toml").write_text(
        'id = "other-ext"\nversion = "0.1.0"\ncontract = "chavanni/1"\n'
    )
    (other / "runner.json").write_text(
        json.dumps(
            {
                "schema": "chavanni-runner-plugin/1",
                "mode": "tool",
                "command": ["chavanni-convert"],
                "env": [],
                "usage": "x",
            }
        )
    )
    idx = json.loads((source_a / "chavanni-marketplace.json").read_text())
    idx["plugins"] = [
        {
            "id": "other-ext",
            "name": "Other",
            "version": "0.1.0",
            "description": "",
            "path": "extensions/other",
        }
    ]
    (source_a / "chavanni-marketplace.json").write_text(json.dumps(idx))
    mkt.update_marketplace(store, "market-a")
    source_b = tmp_path / "market-b"
    _write_custom_marketplace(source_b, plugin_id="held-ext")
    with pytest.raises(RunnerError, match="installed from"):
        mkt.add_marketplace(store, "market-b", str(source_b))


def test_malformed_metadata_errors_are_runner_errors_and_store_states_are_validated(tmp_path: Path, monkeypatch):
    store = _store(tmp_path)
    source = tmp_path / "bad"
    plugin = _write_custom_marketplace(source)
    # Non-UTF8 manifest is refused with RunnerError, not UnicodeDecodeError.
    (plugin / "chavanni-extension.toml").write_bytes(b"\xff\xfeid = 1")
    with pytest.raises(RunnerError):
        mkt.add_marketplace(store, "utf8", str(source))
    # NUL path is refused with RunnerError.
    _write_custom_marketplace(source)
    idx = json.loads((source / "chavanni-marketplace.json").read_text())
    idx["plugins"][0]["path"] = "extensions/\x00demo"
    (source / "chavanni-marketplace.json").write_text(json.dumps(idx))
    with pytest.raises(RunnerError):
        mkt.add_marketplace(store, "nul", str(source))
    # Dangerous loader env prefixes are refused.
    _write_custom_marketplace(source, extra_meta={"env": ["LD_AUDIT"]})
    with pytest.raises(RunnerError, match="environment variable"):
        mkt.add_marketplace(store, "ldaudit", str(source))
    # Git missing/failure converts to RunnerError.
    (source / "chavanni-marketplace.json").write_text(
        json.dumps(
            {
                "schema": "chavanni-marketplace/1",
                "id": "x",
                "name": "X",
                "plugins": [
                    {
                        "id": "demo-ext",
                        "name": "Demo",
                        "version": "0.1.0",
                        "description": "",
                        "path": "extensions/demo",
                    }
                ],
            }
        )
    )
    def no_git(*args, **kwargs):
        raise FileNotFoundError("git not found")

    monkeypatch.setattr(mkt.subprocess, "run", no_git)
    with pytest.raises(RunnerError, match="Could not fetch marketplace"):
        mkt.add_marketplace(store, "gitfail", "https://example.test/market.git")
    # Symlink directory in a tree is rejected by full-tree validation.
    tree = tmp_path / "tree"
    (tree / "sub").mkdir(parents=True)
    (tree / "sub" / "linkdir").symlink_to("/etc")
    with pytest.raises(RunnerError, match="Symbolic link"):
        mkt._validate_tree_no_links(tree)
    # Corrupted state entries are rejected on load.
    store.state_path.write_text(json.dumps({"schema": "chavanni-runner-state/1", "plugins": ["bad"]}))
    with pytest.raises(RunnerError, match="list of objects"):
        store.load()
