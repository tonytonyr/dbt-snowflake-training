"""Shared .env file loading for scripts/ tooling.

A hand-rolled parser rather than a python-dotenv dependency — this project's
scripts have never needed more than KEY=VALUE lines, and it keeps
scripts/requirements.txt minimal.
"""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def load_env(path: Path = REPO_ROOT / ".env") -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.exists():
        return env
    for line in path.read_text().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        env[key.strip()] = value.strip()
    return env
