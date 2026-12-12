"""Layered configuration resolution (CLI > Env > .orbit.json > global config.json > defaults)."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from .constants import DEFAULT_CDP_PORT, DEFAULT_CONFIG, DEFAULT_SELECTORS


@dataclass(frozen=True)
class OrbitConfig:
    """Resolved runtime configuration for an Orbit invocation."""

    mode: str
    model: str
    thinking: str
    context: str
    preset: str
    timeout: float
    port: int
    profile_dir: Path
    data_dir: Path
    expect_model: str

    def to_display_dict(self) -> Dict[str, Any]:
        """Serialize configuration with stringified paths for CLI display."""
        raw = asdict(self)
        raw["profile_dir"] = str(self.profile_dir)
        raw["data_dir"] = str(self.data_dir)
        return raw


def default_data_dir() -> Path:
    """Return persistent data directory (~/.local/share/agy-orbit or ORBIT_DATA_DIR)."""
    env_dir = os.environ.get("ORBIT_DATA_DIR")
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".local" / "share" / "agy-orbit"


def default_config_dir() -> Path:
    """Return Orbit XDG config directory (~/.config/agy-orbit)."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else (Path.home() / ".config")
    return base / "agy-orbit"


def default_config_path() -> Path:
    """Return global Orbit configuration JSON path."""
    return default_config_dir() / "config.json"


def _read_json_dict(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _find_workspace_config_path(work_dir: Path) -> Optional[Path]:
    """Locate `.orbit.json` in work_dir or its enclosing git root."""
    cur = work_dir.resolve()
    for candidate_dir in (cur, *cur.parents):
        cfg = candidate_dir / ".orbit.json"
        if cfg.is_file():
            return cfg
        if (candidate_dir / ".git").exists():
            break
    return None


def _env_overrides() -> Dict[str, Any]:
    mapping = {
        "mode": os.environ.get("ORBIT_MODE"),
        "model": os.environ.get("ORBIT_MODEL"),
        "thinking": os.environ.get("ORBIT_THINKING"),
        "context": os.environ.get("ORBIT_CONTEXT"),
        "preset": os.environ.get("ORBIT_PRESET"),
        "expect_model": os.environ.get("ORBIT_EXPECT_MODEL"),
        "profile_dir": os.environ.get("ORBIT_PROFILE_DIR"),
        "data_dir": os.environ.get("ORBIT_DATA_DIR"),
    }
    out: Dict[str, Any] = {k: v for k, v in mapping.items() if v is not None and v != ""}

    if os.environ.get("ORBIT_TIMEOUT"):
        with contextlib.suppress(ValueError):
            out["timeout"] = float(os.environ["ORBIT_TIMEOUT"])
    if os.environ.get("ORBIT_CDP_PORT"):
        with contextlib.suppress(ValueError):
            out["port"] = int(os.environ["ORBIT_CDP_PORT"])
    return out


def load_config(
    work_dir: Optional[Path] = None,
    overrides: Optional[Dict[str, Any]] = None,
    *,
    global_config_path: Optional[Path] = None,
) -> OrbitConfig:
    """Resolve config via CLI overrides > Env > workspace .orbit.json > global config.json > defaults."""
    resolved_dir = (work_dir or Path.cwd()).resolve()
    merged: Dict[str, Any] = dict(DEFAULT_CONFIG)
    merged["profile_dir"] = Path.home() / ".gemini-task-reviewer"
    merged["data_dir"] = default_data_dir()

    g_path = global_config_path or default_config_path()
    for key, val in _read_json_dict(g_path).items():
        if val is not None:
            merged[key] = val

    ws_cfg_path = _find_workspace_config_path(resolved_dir)
    if ws_cfg_path is not None:
        for key, val in _read_json_dict(ws_cfg_path).items():
            if val is not None:
                merged[key] = val

    for key, val in _env_overrides().items():
        if val is not None:
            merged[key] = val

    if overrides:
        for key, val in overrides.items():
            if val is not None:
                merged[key] = val

    return OrbitConfig(
        mode=str(merged.get("mode", "task")).strip().lower() or "task",
        model=str(merged.get("model", "Neon")),
        thinking=str(merged.get("thinking", "auto")),
        context=str(merged.get("context", "auto")).strip().lower() or "auto",
        preset=str(merged.get("preset", "none")).strip().lower() or "none",
        timeout=float(merged.get("timeout", 900.0)),
        port=int(merged.get("port", DEFAULT_CDP_PORT)),
        profile_dir=Path(str(merged["profile_dir"])),
        data_dir=Path(str(merged["data_dir"])),
        expect_model=str(merged.get("expect_model") or ""),
    )


def save_config(
    updates: Dict[str, Any],
    *,
    scope: str = "global",
    work_dir: Optional[Path] = None,
    global_config_path: Optional[Path] = None,
) -> Path:
    """Persist non-None configuration overrides into global config.json or workspace .orbit.json."""
    target_path = (
        ((work_dir or Path.cwd()).resolve() / ".orbit.json")
        if scope == "workspace"
        else (global_config_path or default_config_path())
    )
    target_path.parent.mkdir(parents=True, exist_ok=True)
    current = _read_json_dict(target_path)
    for key, val in updates.items():
        if val is not None:
            current[key] = str(val) if isinstance(val, Path) else val
    fd, tmp_name = tempfile.mkstemp(dir=str(target_path.parent), prefix=f".{target_path.stem}_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            json.dump(current, tmp_file, indent=2, ensure_ascii=False)
            tmp_file.write("\n")
        for attempt in range(5):
            try:
                os.replace(tmp_name, target_path)
                break
            except PermissionError:  # pragma: no cover - transient Windows file lock
                if attempt == 4:
                    raise
                time.sleep(0.02 * (attempt + 1))
    finally:
        if os.path.exists(tmp_name):
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
    return target_path


def load_selectors(custom_path: Optional[Path] = None) -> Dict[str, Any]:
    """Load default DOM selectors merged with ~/.config/agy-orbit/selectors.json overrides."""
    selectors: Dict[str, Any] = json.loads(json.dumps(DEFAULT_SELECTORS))
    cfg_path = custom_path or (default_config_dir() / "selectors.json")
    overrides = _read_json_dict(cfg_path)
    if overrides:
        selectors.update(overrides)
    return selectors
