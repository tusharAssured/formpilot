"""Settings, read from the environment (and ``.env`` if present).

``.env`` is git-ignored. It holds ANTHROPIC_API_KEY, which is a secret: never
commit it, print it or log it.

    ANTHROPIC_API_KEY=...             required only for compile and runtime mode
    FORMPILOT_MODEL=claude-opus-5-5   model used to compile mappings
    FORMPILOT_EFFORT=high             low | medium | high | xhigh | max
    FORMPILOT_DB=data/formpilot.db    SQLite file
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal .env reader: KEY=VALUE lines, existing environment wins."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens."""

    input: float
    cache_write_5m: float
    cache_write_1h: float
    cache_read: float
    output: float


# Checked against platform.claude.com/docs pricing on 2026-12-17. A model not
# listed here (for example a server-side fallback model) is logged with no cost.
PRICES: dict[str, Price] = {
    "claude-opus-5-5": Price(4.00, 5.00, 8.00, 0.20, 20.00),
    "claude-sonnet-5-5": Price(2.00, 2.50, 4.00, 0.10, 10.00),
}


@dataclass(frozen=True)
class Settings:
    model: str = "claude-opus-5-5"
    effort: str = "high"
    max_tokens: int = 32000
    db_path: Path = ROOT / "data" / "formpilot.db"
    workers: int = 4  # parallel section calls after the first one has written the cache
    cache_ttl: str = "5m"  # all section calls run within minutes of the first; "1h" also works

    @classmethod
    def from_env(cls) -> Settings:
        load_dotenv()
        db = os.environ.get("FORMPILOT_DB")
        return cls(
            model=os.environ.get("FORMPILOT_MODEL", cls.model),
            effort=os.environ.get("FORMPILOT_EFFORT", cls.effort),
            max_tokens=int(os.environ.get("FORMPILOT_MAX_TOKENS", cls.max_tokens)),
            db_path=Path(db) if db else cls.db_path,
            workers=int(os.environ.get("FORMPILOT_WORKERS", cls.workers)),
            cache_ttl=os.environ.get("FORMPILOT_CACHE_TTL", cls.cache_ttl),
        )


def has_credentials() -> bool:
    """An API key in the environment or .env, or a profile from ``ant auth login``."""
    load_dotenv()
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return (config_home / "anthropic").is_dir()
