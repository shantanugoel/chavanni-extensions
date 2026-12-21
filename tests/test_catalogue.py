from __future__ import annotations

import json

from chavanni_marketplace import catalogue


def test_bundled_catalogue_is_valid_and_has_manifests() -> None:
    assert catalogue.validate_catalogue() == []
    market = catalogue.load_marketplace()
    ids = [p["id"] for p in market["plugins"]]
    assert set(ids) == {"mail-fetcher", "corp-action-proposer", "push-cli", "converters"}
    text = catalogue.manifest_text("mail-fetcher")
    assert 'id = "mail-fetcher"' in text
    assert catalogue.main(["list"]) == 0


def _write_plugin_fixture(root, *, plugin_name="Fixture", meta=None, manifest_override=None):
    import json
    from pathlib import Path

    root = Path(root)
    plugin = root / "extensions" / "fixture"
    plugin.mkdir(parents=True)
    market = {
        "schema": "chavanni-marketplace/1",
        "id": "fixture",
        "name": "Fixture",
        "plugins": [
            {
                "id": "fixture-ext",
                "name": plugin_name,
                "version": "0.1.0",
                "description": "test",
                "path": "extensions/fixture",
            }
        ],
    }
    (root / "chavanni-marketplace.json").write_text(json.dumps(market))
    (root / "pyproject.toml").write_text(
        '[project]\nname = "fixture"\nversion = "0.1.0"\n'
        '[project.scripts]\nchavanni-convert = "fixture:main"\n'
    )
    manifest = manifest_override or (
        'id = "fixture-ext"\nversion = "0.1.0"\ncontract = "chavanni/1"\n'
    )
    (plugin / "chavanni-extension.toml").write_text(manifest)
    runner = meta or {
        "schema": "chavanni-runner-plugin/1",
        "mode": "tool",
        "command": ["chavanni-convert"],
        "env": [],
        "usage": "chavanni-convert fixture.csv",
    }
    (plugin / "runner.json").write_text(
        runner if isinstance(runner, str) else json.dumps(runner)
    )


def test_catalogue_validation_rejects_malformed_and_unusable_metadata(tmp_path) -> None:
    import json

    # Valid fixture with an installed console script passes.
    _write_plugin_fixture(tmp_path)
    assert catalogue.validate_catalogue(tmp_path) == []
    assert catalogue.main(["validate", str(tmp_path)]) == 0
    # Missing name.
    _write_plugin_fixture(tmp_path / "missing-name", plugin_name="")
    assert any("name" in e for e in catalogue.validate_catalogue(tmp_path / "missing-name"))
    # Unknown tool command.
    _write_plugin_fixture(
        tmp_path / "bad-command",
        meta={
            "schema": "chavanni-runner-plugin/1",
            "mode": "tool",
            "command": ["does-not-exist"],
            "env": [],
            "usage": "nope",
        },
    )
    assert any("command" in e for e in catalogue.validate_catalogue(tmp_path / "bad-command"))
    # Symlinks and special files inside a plugin folder are rejected.
    import os

    symlink_root = tmp_path / "symlink-market"
    _write_plugin_fixture(symlink_root)
    os.symlink("/etc/passwd", symlink_root / "extensions" / "fixture" / "leak.txt")
    errors = catalogue.validate_catalogue(symlink_root)
    assert any("symbolic link" in error for error in errors)
    # A symlinked metadata file is reported without reading through the link.
    symlink_meta = tmp_path / "symlink-meta"
    _write_plugin_fixture(symlink_meta)
    manifest = symlink_meta / "extensions" / "fixture" / "chavanni-extension.toml"
    manifest.unlink()
    os.symlink("/etc/passwd", manifest)
    errors = catalogue.validate_catalogue(symlink_meta)
    assert any("symbolic link" in error for error in errors)
    assert not any("chavanni-extension.toml" in error and "symbolic link" not in error for error in errors)
    # Intermediate plugin paths, index and marketplace root symlinks are rejected like the runner.
    intermediate = tmp_path / "intermediate-link"
    _write_plugin_fixture(intermediate)
    (intermediate / "extensions").rename(intermediate / "real-extensions")
    os.symlink("real-extensions", intermediate / "extensions")
    assert any(
        "symbolic link" in error
        for error in catalogue.validate_catalogue(intermediate)
    )
    index_link = tmp_path / "index-link"
    _write_plugin_fixture(index_link)
    (index_link / "chavanni-marketplace.json").rename(index_link / "real-index.json")
    os.symlink("real-index.json", index_link / "chavanni-marketplace.json")
    assert any(
        "symbolic link" in error
        for error in catalogue.validate_catalogue(index_link)
    )
    root_link = tmp_path / "root-link"
    os.symlink(index_link, root_link)
    assert any(
        "symbolic link" in error
        for error in catalogue.validate_catalogue(root_link)
    )
    # ".".path is not a valid relative plugin path.
    dot_path = tmp_path / "dot-path"
    _write_plugin_fixture(dot_path)
    index = dot_path / "chavanni-marketplace.json"
    data = json.loads(index.read_text())
    data["plugins"][0]["path"] = "."
    index.write_text(json.dumps(data))
    assert any(
        "relative" in error or "inside" in error
        for error in catalogue.validate_catalogue(dot_path)
    )
    # A FIFO fallback index is rejected as a non-regular file without hanging.
    fifo_root = tmp_path / "fifo-index"
    _write_plugin_fixture(fifo_root)
    (fifo_root / "chavanni-marketplace.json").unlink()
    os.mkfifo(fifo_root / "marketplace.json")
    fifo_errors = catalogue.validate_catalogue(fifo_root)
    assert any("regular file" in error for error in fifo_errors), fifo_errors
    # Array JSON structures must not crash validation.
    root = tmp_path / "array-market"
    root.mkdir()
    (root / "chavanni-marketplace.json").write_text("[]")
    assert catalogue.validate_catalogue(root)
    _write_plugin_fixture(tmp_path / "array-runner", meta="[]")
    assert any("object" in e for e in catalogue.validate_catalogue(tmp_path / "array-runner"))
    # Tool requires usage.
    _write_plugin_fixture(
        tmp_path / "no-usage",
        meta={
            "schema": "chavanni-runner-plugin/1",
            "mode": "tool",
            "command": ["chavanni-convert"],
            "env": [],
        },
    )
    assert any("usage" in e for e in catalogue.validate_catalogue(tmp_path / "no-usage"))
