"""Load API settings from environment variables or a local .env file."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

_KEY_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DEFAULT_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"

DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEFAULT_DEEPSEEK_MODEL = "deepseek-chat"


@dataclass(frozen=True)
class DeepSeekConfig:
    api_key: str
    base_url: str
    model: str


def env_file_path() -> Path:
    """Return the configured .env path; MEET_HALFWAY_ENV_FILE can override it."""
    override = os.environ.get("MEET_HALFWAY_ENV_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return _DEFAULT_ENV_FILE


def load_env(path: str | Path | None = None) -> dict[str, str]:
    """Read a .env file and fill missing environment variables.

    Existing non-empty environment variables take precedence over file values.
    The file is optional; a missing or unreadable file yields no settings.
    """
    target = Path(path).expanduser() if path is not None else env_file_path()
    try:
        text = target.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return {}

    loaded: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("export "):
            line = line.removeprefix("export ").lstrip()

        name, separator, value = line.partition("=")
        if not separator:
            continue
        name = name.strip()
        if not _KEY_PATTERN.fullmatch(name):
            continue
        value = _clean_value(value.strip())
        if not value:
            continue

        loaded[name] = value
        if not os.environ.get(name):
            os.environ[name] = value
    return loaded


def get_setting(name: str, default: str | None = None) -> str | None:
    """Return an environment or .env value, falling back to ``default``."""
    value = os.environ.get(name)
    if value is None or not value.strip():
        load_env()
        value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip()


def get_amap_key() -> str | None:
    return get_setting("AMAP_WEB_KEY")


def get_deepseek_config() -> DeepSeekConfig | None:
    """Return the DeepSeek settings for the planning Agent, if configured."""
    api_key = get_setting("DEEPSEEK_API_KEY")
    if not api_key:
        return None
    base_url = get_setting("DEEPSEEK_BASE_URL", DEFAULT_DEEPSEEK_BASE_URL) or DEFAULT_DEEPSEEK_BASE_URL
    model = get_setting("DEEPSEEK_MODEL", DEFAULT_DEEPSEEK_MODEL) or DEFAULT_DEEPSEEK_MODEL
    return DeepSeekConfig(api_key=api_key, base_url=base_url.rstrip("/"), model=model)


def _clean_value(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    # Allow an inline comment only when separated from the value by whitespace.
    if " #" in value:
        value = value.split(" #", 1)[0].rstrip()
    return value
