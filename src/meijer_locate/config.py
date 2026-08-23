"""User configuration and the on-disk home directory layout."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

__all__ = ["Config", "home_dir", "load_config"]

DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

CONFIG_TEMPLATE = """# meijer-locate configuration
# store_id = "123"          # your Meijer store number; --store overrides
# headless = true
# location_ttl_hours = 168  # aisle assignments change slowly
# price_ttl_hours = 12
# min_interval_seconds = 1.0
# max_requests = 200
# timeout_seconds = 30
"""


def home_dir() -> Path:
    """Where profile, cache, captured endpoints and debug dumps live."""
    override = os.environ.get("MEIJER_LOCATE_HOME")
    path = Path(override) if override else Path.home() / ".meijer-locate"
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass
class Config:
    store_id: str | None = None
    headless: bool = True
    location_ttl_hours: float = 168.0
    price_ttl_hours: float = 12.0
    min_interval_seconds: float = 1.0
    max_requests: int = 200
    timeout_seconds: float = 30.0
    base_url: str = "https://www.meijer.com"
    user_agent: str = DEFAULT_UA

    @property
    def home(self) -> Path:
        return home_dir()

    @property
    def profile_dir(self) -> Path:
        return self.home / "profile"

    @property
    def cache_path(self) -> Path:
        return self.home / "cache.db"

    @property
    def endpoints_path(self) -> Path:
        return self.home / "endpoints.json"

    @property
    def cookies_path(self) -> Path:
        return self.home / "cookies.json"

    @property
    def selectors_path(self) -> Path:
        return self.home / "selectors.json"

    @property
    def debug_dir(self) -> Path:
        return self.home / "debug"


def load_config() -> Config:
    path = home_dir() / "config.toml"
    if not path.exists():
        path.write_text(CONFIG_TEMPLATE)
        return Config()
    data = tomllib.loads(path.read_text())
    cfg = Config()
    for key, value in data.items():
        if hasattr(cfg, key):
            setattr(cfg, key, value)
    if cfg.store_id is not None:
        cfg.store_id = str(cfg.store_id)
    return cfg
