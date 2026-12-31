"""Optional per-repo defaults from `.scope.toml`. Command-line flags win over it."""

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

from .llm import ScopeError


@dataclass
class Config:
    model: str = "claude-opus-5-6"
    selector_model: str = "claude-haiku-5-5"
    budget: int = 60_000  # kept every needed file whole in 48 of 49 benchmark tasks
    exclude: list[str] = field(default_factory=list)  # .gitignore-style patterns


def load_config(root: Path) -> Config:
    path = root / ".scope.toml"
    if not path.is_file():
        return Config()
    try:
        data = tomllib.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as e:
        raise ScopeError(f"Could not read .scope.toml: {e}") from e
    config = Config()
    for key, value in data.items():
        # A misspelt `exclude` must fail loudly, not quietly send files it meant to hide.
        if key not in {f.name for f in fields(Config)}:
            raise ScopeError(f"Unknown setting in .scope.toml: {key}")
        if type(value) is not type(getattr(config, key)):
            raise ScopeError(f"Wrong type for {key} in .scope.toml")
        setattr(config, key, value)
    return config
