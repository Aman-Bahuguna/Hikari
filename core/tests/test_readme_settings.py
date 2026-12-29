"""Every setting config.py reads must be listed in core/README.md, so the table cannot fall behind."""

import re
from pathlib import Path

CORE = Path(__file__).resolve().parent.parent


def test_readme_lists_every_setting():
    config = (CORE / "hikari_core" / "config.py").read_text()
    readme = (CORE / "README.md").read_text()

    env_vars = set(re.findall(r"HIKARI_[A-Z_]+", config))
    # HIKARI_KEY_ is a prefix (HIKARI_KEY_<PROVIDER>), documented as such.
    missing_env = sorted(name for name in env_vars if name not in readme)
    assert not missing_env, f"env vars read by config.py but missing from core/README.md: {missing_env}"

    flags = set(re.findall(r'add_argument\(\s*"(--[a-z-]+)"', config))
    missing_flags = sorted(flag for flag in flags if flag not in readme)
    assert not missing_flags, f"flags defined in config.py but missing from core/README.md: {missing_flags}"
