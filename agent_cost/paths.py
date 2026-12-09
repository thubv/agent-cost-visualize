import os
import sys
from pathlib import Path

APP = "agent-cost-visualize"


def _env_dir(name: str) -> Path | None:
    value = os.environ.get(name)
    return Path(value) if value else None


def cache_dir() -> Path:
    if sys.platform == "win32":
        return (_env_dir("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / APP / "cache"
    return (_env_dir("XDG_CACHE_HOME") or Path.home() / ".cache") / APP


def config_candidates() -> list[Path]:
    legacy = Path.home() / ".config" / APP / "config.json"
    if sys.platform == "win32":
        return [(_env_dir("APPDATA") or Path.home() / "AppData" / "Roaming") / APP / "config.json"]
    primary = (_env_dir("XDG_CONFIG_HOME") or Path.home() / ".config") / APP / "config.json"
    return [primary] if primary == legacy else [primary, legacy]


def user_config() -> Path:
    candidates = config_candidates()
    return next((path for path in candidates if path.exists()), candidates[0])


def report_dir() -> Path:
    return Path.home() / "agent-cost-report"
