"""Load and access analysis rules from rules.toml."""

import re
import tomllib
from pathlib import Path

_rules: dict | None = None


def _find_rules_file() -> Path:
    """Search for rules.toml: cwd, then package parent, then package dir."""
    candidates = [
        Path.cwd() / "rules.toml",
        Path(__file__).resolve().parent.parent / "rules.toml",
        Path(__file__).resolve().parent / "rules.toml",
    ]
    for p in candidates:
        if p.is_file():
            return p
    raise FileNotFoundError(
        f"rules.toml not found. Searched: {[str(c) for c in candidates]}"
    )


def load_rules(path: str | Path | None = None) -> dict:
    global _rules
    if path:
        p = Path(path)
    else:
        p = _find_rules_file()
    with open(p, "rb") as f:
        _rules = tomllib.load(f)
    return _rules


def get_rules() -> dict:
    if _rules is None:
        load_rules()
    return _rules


def get_column_antipatterns() -> list[re.Pattern]:
    rules = get_rules()
    patterns = []
    for entry in rules.get("column_name_antipatterns", []):
        patterns.append(re.compile(entry["pattern"], re.I))
    return patterns
