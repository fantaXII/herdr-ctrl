"""Sync herdr's agent-detection manifests with HUD-compatible bottom-line windows.

Custom status lines (e.g. multi-line HUDs under the prompt/dialog box) push
dialog key-hint lines above herdr's default ``bottom_non_empty_lines(2)``
region. This module derives managed local overrides under herdr's config
directory from herdr's cached remote manifests while never overwriting
user-authored overrides.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterable

MARKER_PREFIX = "# managed by hctrl "
PATCH_VERSION = 1
MIN_BOTTOM_LINES = 10
DEFAULT_HUD_KINDS = ("claude", "opencode", "agy")

# Kind-specific policy overrides: each entry may specify
#   - "min_bottom_lines": int (defaults to MIN_BOTTOM_LINES)
#   - "transform": Callable[[str], str] (optional post-widening transform)
# Unlisted kinds automatically inherit MIN_BOTTOM_LINES.
MANIFEST_POLICIES: dict[str, dict[str, Any]] = {}

_KIND_RE = re.compile(r"[a-z0-9_-]+")
_VERSION_RE = re.compile(r'^\s*version\s*=\s*"([^"]+)"', re.M)
_BOTTOM_REGION_RE = re.compile(r'(region\s*=\s*"bottom_non_empty_lines\()(\d+)(\)")')


def herdr_remote_dir() -> Path:
    state = os.environ.get("HC_HERDR_STATE_DIR")
    if state:
        return Path(state) / "agent-detection" / "remote"
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "state"
    return base / "herdr" / "agent-detection" / "remote"


def herdr_local_dir() -> Path:
    cfg = os.environ.get("HC_HERDR_CONFIG_DIR")
    if cfg:
        return Path(cfg) / "agent-detection"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "herdr" / "agent-detection"


def widen_bottom_regions(text: str, min_lines: int = MIN_BOTTOM_LINES) -> tuple[str, bool]:
    changed = False

    def _replace(m: re.Match[str]) -> str:
        nonlocal changed
        if int(m.group(2)) < min_lines:
            changed = True
            return f"{m.group(1)}{min_lines}{m.group(3)}"
        return m.group(0)

    out = _BOTTOM_REGION_RE.sub(_replace, text)
    return out, changed


def transform_manifest(kind: str, remote_text: str) -> tuple[str | None, str]:
    vm = _VERSION_RE.search(remote_text)
    version = vm.group(1) if vm else "unknown"
    policy = MANIFEST_POLICIES.get(kind, {})
    min_lines = policy.get("min_bottom_lines", MIN_BOTTOM_LINES)
    patched, changed = widen_bottom_regions(remote_text, min_lines=min_lines)
    transform_fn = policy.get("transform")
    if callable(transform_fn):
        after = transform_fn(patched)
        if after != patched:
            patched = after
            changed = True
    if not changed:
        return None, version
    header = f"{MARKER_PREFIX}(hud-compat v{PATCH_VERSION}; source_version={version})\n"
    return header + patched, version


def is_managed(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        with path.open("r", encoding="utf-8") as f:
            first = f.readline()
    except OSError:
        return False
    return first.startswith(MARKER_PREFIX)


def managed_kinds(local_dir: Path | None = None) -> list[str]:
    ldir = local_dir if local_dir is not None else herdr_local_dir()
    if not ldir.is_dir():
        return []
    return sorted(p.stem for p in ldir.glob("*.toml") if is_managed(p))


def sync_kind(kind: str, remote_dir: Path | None = None, local_dir: Path | None = None) -> str:
    if not isinstance(kind, str) or not _KIND_RE.fullmatch(kind):
        raise ValueError(f"invalid manifest kind: {kind!r}")
    rdir = remote_dir if remote_dir is not None else herdr_remote_dir()
    ldir = local_dir if local_dir is not None else herdr_local_dir()
    remote = rdir / f"{kind}.toml"
    if not remote.is_file():
        return "missing_remote"
    local = ldir / f"{kind}.toml"
    if local.exists() and not is_managed(local):
        return "skipped_user"
    remote_text = remote.read_text(encoding="utf-8")
    patched, _version = transform_manifest(kind, remote_text)
    if patched is None:
        if local.exists():
            local.unlink()
            return "retired"
        return "noop"
    if local.exists():
        try:
            if local.read_text(encoding="utf-8") == patched:
                return "unchanged"
        except OSError:
            pass
    ldir.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=ldir, prefix=f".{kind}.", suffix=".tmp", delete=False
        ) as tf:
            tmp_path = tf.name
            tf.write(patched)
        os.replace(tmp_path, local)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return "updated"


def sync_manifests(
    kinds: Iterable[str] | None = None,
    remote_dir: Path | None = None,
    local_dir: Path | None = None,
    reload_fn: Callable[[], None] | None = None,
) -> dict[str, str]:
    seen: set[str] = set()
    targets: list[str] = []
    for k in (*list(kinds or ()), *DEFAULT_HUD_KINDS, *managed_kinds(local_dir)):
        if k and k not in seen:
            seen.add(k)
            targets.append(k)
    results: dict[str, str] = {}
    for k in targets:
        results[k] = sync_kind(k, remote_dir=remote_dir, local_dir=local_dir)
    if any(st in ("updated", "retired") for st in results.values()):
        if reload_fn is not None:
            reload_fn()
        else:
            try:
                subprocess.run(
                    ["herdr", "server", "reload-agent-manifests"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
    return results
