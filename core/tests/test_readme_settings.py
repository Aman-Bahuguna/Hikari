"""Every setting config.py reads must have a row in core/README.md's settings tables, so they cannot fall behind."""

import re
from pathlib import Path

CORE = Path(__file__).resolve().parent.parent


def _table_names(readme: str) -> set[str]:
    """Flags and environment variables named in the first two cells of the settings tables' rows."""
    section = readme.split("### Other options", 1)[1].split("\n## ", 1)[0]
    names: set[str] = set()
    for line in section.splitlines():
        if line.startswith("| "):
            flag_cell, env_cell = line.split("|")[1:3]
            names.update(re.findall(r"`([^`]+)`", flag_cell + env_cell))
    return names


def test_readme_lists_every_setting():
    config = (CORE / "hikari_core" / "config.py").read_text(encoding="utf-8")
    names = _table_names((CORE / "README.md").read_text(encoding="utf-8"))

    # Whole names only: the prefix in HIKARI_KEY_<PROVIDER> has no row, it is described above the tables.
    env_vars = set(re.findall(r"HIKARI_[A-Z_]*[A-Z]\b", config))
    assert env_vars, "no settings found in config.py"
    missing_env = sorted(env_vars - names)
    assert not missing_env, f"env vars read by config.py but missing from core/README.md: {missing_env}"

    flags = set(re.findall(r'add_argument\(\s*"(--[a-z0-9-]+)"', config))
    assert flags, "no flags found in config.py"
    missing_flags = sorted(flags - names)
    assert not missing_flags, f"flags defined in config.py but missing from core/README.md: {missing_flags}"
