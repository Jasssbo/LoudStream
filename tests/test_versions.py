"""The same version is written in several files; a release must not ship two different ones."""

import re
import tomllib
from pathlib import Path

from loudstream_core import __version__

ROOT = Path(__file__).parents[1]


def test_all_files_have_the_same_version():
    installer = (ROOT / "Windows" / "installer.iss").read_text(encoding="utf-8")
    assert re.search(r'MyAppVersion "(.+)"', installer)[1] == __version__
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == __version__


def test_lock_file_matches_the_requirements():
    """CI and the installer use only the lock: a version changed elsewhere would have no effect."""
    def pins(name):
        text = (ROOT / name).read_text(encoding="utf-8")
        return dict(re.findall(r"^([\w.-]+)==([^\s;]+)", text, re.M))
    lock = pins("requirements.lock")
    for name in ("src/requirements.txt", "requirements-dev.txt", "Windows/requirements-build.txt"):
        assert pins(name) and pins(name).items() <= lock.items(), name
