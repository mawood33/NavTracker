"""Load a ``.env`` file without overriding variables already set.

Docker Compose injects ``.env`` itself. ``python -m analytics.main`` and
``python -m app.main`` call this so the same file works in a local
terminal on Windows or Linux. Existing environment variables win.

The working directory is checked first, then each parent of this package
until the repository root (the directory that holds ``pyproject.toml``
and ``analytics``). A UTF-8 BOM, which Notepad on Windows writes, is
ignored.
"""

import os
from pathlib import Path


def load_env_file(path: Path | None = None) -> None:
    """Set missing environment keys from ``path`` or the discovered files.

    A missing file is ignored. An explicit ``path`` is the only file read.
    """

    files = (path,) if path is not None else env_search_paths(Path.cwd(), Path(__file__))
    for file in files:
        _load_env_path(file)


def env_search_paths(cwd: Path, module_file: Path) -> tuple[Path, ...]:
    """``.env`` in ``cwd``, then the repository root that contains ``module_file``."""

    found: list[Path] = []
    seen: set[Path] = set()
    candidates = [cwd / ".env"]
    for parent in module_file.resolve().parents:
        candidates.append(parent / ".env")
        if (parent / "pyproject.toml").is_file() and (parent / "analytics").is_dir():
            break
    for candidate in candidates:
        if not candidate.is_file():
            continue
        resolved = candidate.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        found.append(candidate)
    return tuple(found)


def _load_env_path(file: Path) -> None:
    if not file.is_file():
        return
    for raw in file.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        name = key.strip()
        if not name or name in os.environ:
            continue
        os.environ[name] = _unquote(value.strip())


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value
