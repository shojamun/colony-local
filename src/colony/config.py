"""Settings from environment variables, with safe local defaults."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path


def fingerprint(names: Iterable[str], src: Path = Path(__file__).parent) -> str:
    """Changes when these modules or folders of Colony do. Take it when a program starts: the files
    may be newer than the code that is running."""
    h = hashlib.sha256()
    for name in names:
        path = src / name
        files = path.rglob("*.*") if path.is_dir() else [path.with_suffix(".py")]
        for f in sorted(f for f in files if f.suffix in (".py", ".md", ".json")):
            h.update(f.read_bytes())
    return h.hexdigest()[:16]


@dataclass(frozen=True)
class Settings:
    home: Path
    ollama_url: str
    claude_weekly_calls: int

    @property
    def db_path(self) -> Path:
        return self.home / "colony.db"

    @property
    def log_path(self) -> Path:
        return self.home / "logs" / "events.jsonl"

    @classmethod
    def from_env(cls) -> Settings:
        home = Path(os.environ.get("COLONY_HOME", "var")).resolve()
        home.mkdir(parents=True, exist_ok=True)
        return cls(
            home=home,
            ollama_url=os.environ.get("COLONY_OLLAMA_URL", "http://127.0.0.1:11434"),
            claude_weekly_calls=int(os.environ.get("COLONY_CLAUDE_WEEKLY_CALLS", "100")),
        )
