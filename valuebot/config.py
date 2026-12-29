from __future__ import annotations

import hashlib
import json
import os
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("VALUEBOT_DATA") or ROOT)  # the database lives here
Config = dict[str, dict[str, Any]]


def load_config(path: Path | None = None) -> Config:
    with open(path or ROOT / "config.toml", "rb") as f:
        cfg = tomllib.load(f)
    v = cfg["valuation"]
    if v["terminal_growth_high"] > 0.025:
        raise ValueError("terminal_growth_high must not exceed 0.025")
    if v["min_discount_rate"] < 0.09:
        raise ValueError("min_discount_rate must be at least 0.09")
    return cfg


def config_hash(cfg: Config) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()[:12]


def load_env(path: Path | None = None) -> None:
    """Read .env without overriding variables that are already set."""
    p = path or ROOT / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip("\"'")
        if value:
            os.environ.setdefault(key.strip(), value)
