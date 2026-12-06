"""Tests for herdr_ctl.manifests (HUD-compatible herdr manifest sync)."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from herdr_ctl import cli, manifests


def test_widen_bottom_regions_and_transform_manifest(monkeypatch):
    agy_remote = 'version = "1.0"\nregion = "bottom_non_empty_lines(2)"\n'
    patched, ver = manifests.transform_manifest("agy", agy_remote)
    assert ver == "1.0"
    assert patched is not None
    assert patched.startswith(manifests.MARKER_PREFIX)
    assert 'region = "bottom_non_empty_lines(10)"' in patched

    claude_remote = (
        'version = "2.1"\n'
        'region = "bottom_non_empty_lines(3)"\n'
        'region = "bottom_non_empty_lines(5)"\n'
        'region = "bottom_non_empty_lines(12)"\n'
    )
    c_patched, c_ver = manifests.transform_manifest("claude", claude_remote)
    assert c_ver == "2.1"
    assert c_patched is not None
    assert c_patched.count('region = "bottom_non_empty_lines(10)"') == 2
    assert 'region = "bottom_non_empty_lines(12)"' in c_patched

    opencode_remote = 'version = "1.5"\nregion = "last_lines(4)"\n'
    o_patched, o_ver = manifests.transform_manifest("opencode", opencode_remote)
    assert o_ver == "1.5"
    assert o_patched is None

    grok_remote = 'version = "0.9"\nregion = "bottom_non_empty_lines(2)"\n'
    g_patched, _ = manifests.transform_manifest("grok", grok_remote)
    assert g_patched is not None
    assert 'region = "bottom_non_empty_lines(10)"' in g_patched

    monkeypatch.setitem(
        manifests.MANIFEST_POLICIES,
        "custom",
        {"min_bottom_lines": 14, "transform": lambda s: s + "# extra\n"},
    )
    cust_patched, _ = manifests.transform_manifest("custom", 'version = "1.0"\nregion = "bottom_non_empty_lines(2)"\n')
    assert cust_patched is not None
    assert 'region = "bottom_non_empty_lines(14)"' in cust_patched
    assert cust_patched.endswith("# extra\n")


def test_sync_manifests_lifecycle(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("HC_HERDR_STATE_DIR", str(state_dir))
    monkeypatch.setenv("HC_HERDR_CONFIG_DIR", str(cfg_dir))

    rdir = manifests.herdr_remote_dir()
    ldir = manifests.herdr_local_dir()
    rdir.mkdir(parents=True)
    (rdir / "agy.toml").write_text('version = "1.0"\nregion = "bottom_non_empty_lines(2)"\n', encoding="utf-8")

    reloads = []
    res1 = manifests.sync_manifests(kinds=["agy"], reload_fn=lambda: reloads.append(1))
    assert res1["agy"] == "updated"
    assert len(reloads) == 1
    assert manifests.is_managed(ldir / "agy.toml")

    # Idempotent re-run
    res2 = manifests.sync_manifests(kinds=["agy"], reload_fn=lambda: reloads.append(1))
    assert res2["agy"] == "unchanged"
    assert len(reloads) == 1

    # User-authored file without marker is never overwritten
    (rdir / "claude.toml").write_text('version = "1.0"\nregion = "bottom_non_empty_lines(3)"\n', encoding="utf-8")
    (ldir / "claude.toml").write_text('region = "bottom_non_empty_lines(4)"\n', encoding="utf-8")
    res3 = manifests.sync_manifests(kinds=["claude"], reload_fn=lambda: reloads.append(1))
    assert res3["claude"] == "skipped_user"
    assert (ldir / "claude.toml").read_text(encoding="utf-8") == 'region = "bottom_non_empty_lines(4)"\n'
    assert len(reloads) == 1

    # Remote version bump re-merges
    (rdir / "agy.toml").write_text('version = "1.1"\nregion = "bottom_non_empty_lines(2)"\n', encoding="utf-8")
    res4 = manifests.sync_manifests(kinds=["agy"], reload_fn=lambda: reloads.append(1))
    assert res4["agy"] == "updated"
    assert "source_version=1.1" in (ldir / "agy.toml").read_text(encoding="utf-8")
    assert len(reloads) == 2

    # Upstream already widened -> managed file retired
    (rdir / "agy.toml").write_text('version = "1.2"\nregion = "bottom_non_empty_lines(12)"\n', encoding="utf-8")
    res5 = manifests.sync_manifests(kinds=["agy"], reload_fn=lambda: reloads.append(1))
    assert res5["agy"] == "retired"
    assert not (ldir / "agy.toml").exists()
    assert len(reloads) == 3

    # Missing remote
    res6 = manifests.sync_manifests(kinds=["nonexistent"], reload_fn=lambda: reloads.append(1))
    assert res6["nonexistent"] == "missing_remote"
    assert len(reloads) == 3

    # Invalid kind name
    with pytest.raises(ValueError):
        manifests.sync_kind("../x")


def test_cli_sync_manifests_hook():
    with patch("herdr_ctl.manifests.sync_manifests", return_value={"agy": "updated"}) as m_sync:
        rc = cli.main(["_sync-manifests"])
    assert rc == 0
    m_sync.assert_called_once_with()
