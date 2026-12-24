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
