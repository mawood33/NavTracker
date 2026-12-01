"""``.env`` loading does not override variables already in the environment."""

import os
from pathlib import Path

from navtracker_common.envfile import env_search_paths, load_env_file


def test_load_env_file_fills_missing_keys_only(monkeypatch, tmp_path):
    monkeypatch.setenv("KEEP", "set")
    path = tmp_path / ".env"
    path.write_text(
        "\n".join(
            [
                "# comment",
                "KEEP=no",
                "NEW=value",
                'export QUOTED="a b"',
                "BLANK=",
            ]
        ),
        encoding="utf-8",
    )
    load_env_file(path)
    assert os.environ["KEEP"] == "set"
    assert os.environ["NEW"] == "value"
    assert os.environ["QUOTED"] == "a b"
    assert os.environ["BLANK"] == ""


def test_env_file_ignores_a_utf8_bom(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("BOM_KEY", raising=False)
    path = tmp_path / ".env"
    path.write_bytes(b"\xef\xbb\xbfBOM_KEY=57600\n")
    load_env_file(path)
    assert os.environ["BOM_KEY"] == "57600"


def test_env_search_finds_the_working_directory_and_the_repo_root(tmp_path: Path):
    root = tmp_path / "repo"
    (root / "analytics").mkdir(parents=True)
    (root / "pyproject.toml").write_text("", encoding="utf-8")
    (root / ".env").write_text("FROM_ROOT=1\n", encoding="utf-8")
    module = root / "pkg" / "mod.py"
    module.parent.mkdir()
    module.write_text("", encoding="utf-8")
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / ".env").write_text("FROM_CWD=1\n", encoding="utf-8")
    assert env_search_paths(other, module) == (other / ".env", root / ".env")
