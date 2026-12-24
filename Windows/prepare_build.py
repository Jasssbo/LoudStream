"""Download ffplay and collect the licences of everything the installer ships.

Run it before the Inno Setup compiler, in the environment that runs PyInstaller.
"""

import hashlib
import importlib.metadata
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

from packaging.requirements import Requirement

HERE = Path(__file__).resolve().parent
FFMPEG_DIR, LICENSE_DIR = HERE / "ffmpeg_bin", HERE / "licenses"

# To update: change all four. The hash is shown on the release page of the build.
FFMPEG_VERSION = "9.1"
FFMPEG_URL = ("https://github.com/GyanD/codexffmpeg/releases/download/"
              f"{FFMPEG_VERSION}/ffmpeg-{FFMPEG_VERSION}-essentials_build.zip")
FFMPEG_SHA256 = "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd"
FFMPEG_SOURCE = "https://github.com/FFmpeg/FFmpeg/commit/74e4393595"

NOTICE = """LoudStream is free software under the GNU GPL, version 3 or later:
https://github.com/Jasssbo/LoudStream

It is distributed with these programs and libraries. Their licences are in this folder.

ffplay {ffmpeg}, unmodified, GNU GPL version 3
  Build:         {url}
  Source:        {source}
  Configuration: ffplay/README.txt

FFmpeg libraries inside PyAV {av}
  Build scripts and sources: https://github.com/PyAV-Org/pyav-ffmpeg

Python {python}
{packages}
"""


def fetch_ffplay() -> None:
    archive = HERE / "build" / f"ffmpeg-{FFMPEG_VERSION}.zip"
    if not archive.is_file():
        archive.parent.mkdir(exist_ok=True)
        partial = archive.with_suffix(".part")
        with urllib.request.urlopen(FFMPEG_URL, timeout=60) as response, open(partial, "wb") as out:
            shutil.copyfileobj(response, out)
        partial.replace(archive)
    with open(archive, "rb") as f:
        found = hashlib.file_digest(f, "sha256").hexdigest()
    if found != FFMPEG_SHA256:
        sys.exit(f"{archive} is not the expected file: its SHA-256 is {found}")
    targets = {"bin/ffplay.exe": FFMPEG_DIR / "ffplay.exe",
               "LICENSE": LICENSE_DIR / "ffplay" / "LICENSE.txt",
               "README.txt": LICENSE_DIR / "ffplay" / "README.txt"}
    with zipfile.ZipFile(archive) as z:
        for name, target in targets.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(f"ffmpeg-{FFMPEG_VERSION}-essentials_build/{name}") as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)


def shipped_packages() -> dict[str, importlib.metadata.Distribution]:
    """The packages in requirements.txt and all they need, plus PyInstaller, whose loader is in the .exe."""
    lines = (HERE.parent / "src" / "requirements.txt").read_text(encoding="utf-8").splitlines()
    waiting, found = [*filter(None, map(str.strip, lines)), "pyinstaller"], {}
    while waiting:
        requirement = Requirement(waiting.pop())
        if requirement.marker and not requirement.marker.evaluate({"extra": ""}):
            continue
        dist = importlib.metadata.distribution(requirement.name)
        if dist.name not in found:
            found[dist.name] = dist
            waiting += [] if dist.name == "pyinstaller" else dist.requires or []
    return found


def collect_licenses() -> None:
    packages = shipped_packages()
    for name, dist in packages.items():
        files = [f for f in dist.files or [] if f.suffix not in (".py", ".pyc")
                 and any(word in f.name.upper() for word in ("LICEN", "COPYING", "NOTICE"))]
        if not files:
            sys.exit(f"No licence found for {name}")
        for number, file in enumerate(files):
            target = LICENSE_DIR / name / (file.name if number == 0 else f"{number}-{file.name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file.locate(), target)
    python = Path(sys.base_prefix) / "LICENSE.txt"
    text = python.read_text(encoding="utf-8") if python.is_file() else (
        f"{sys.copyright}\n\nhttps://docs.python.org/{sys.version_info.major}.{sys.version_info.minor}/license.html\n")
    (LICENSE_DIR / "Python.txt").write_text(text, encoding="utf-8")
    (LICENSE_DIR / "THIRD-PARTY.txt").write_text(NOTICE.format(
        ffmpeg=FFMPEG_VERSION, url=FFMPEG_URL, source=FFMPEG_SOURCE, av=packages["av"].version,
        python=sys.version.split()[0],
        packages="\n".join(f"{n} {packages[n].version}" for n in sorted(packages, key=str.lower)),
    ), encoding="utf-8")


if __name__ == "__main__":
    for folder in (FFMPEG_DIR, LICENSE_DIR):
        folder.mkdir(exist_ok=True)
    fetch_ffplay()
    collect_licenses()
    print(f"Ready: {FFMPEG_DIR / 'ffplay.exe'} and {LICENSE_DIR}")
