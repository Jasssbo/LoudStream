---
name: windows-release
description: Build and check the Windows executable and installer. Use when changing LoudStream.spec, installer.iss or dependencies, or when preparing a release.
---

# Windows release

1. Set the same version in `src/loudstream_core/__init__.py`, `pyproject.toml` and `Windows/installer.iss`, and in the README badges. Put the release date in `CHANGELOG.md`.
2. CI is green. Its job `windows-installer` builds the installer, installs it and runs `tests/test_packaged.py`.
3. Publish the `LoudStream_installer` artifact of that run.
4. The package has no personal files: only `standards.json` and `Default.csv` under `customization`. The spec lists them one by one for this reason.
5. Attach the FFmpeg source named in `licenses/THIRD-PARTY.txt` to the release: ffplay is GPL.
6. A person does the checks in `docs/RELEASE.md`. You cannot: remind them, and never report them as done. If a change needs another manual check, add it there.

## Build by hand
On Windows, in the main folder, in this order (the same as in CI):
```bash
pip install --require-hashes -r requirements.lock
python Windows/prepare_build.py      # fetches ffplay.exe by checksum, collects the licences
pyinstaller --distpath Windows/dist --workpath Windows/build Windows/LoudStream.spec
iscc Windows/installer.iss
```

## Change a dependency
Change the version in `src/requirements.txt`, `requirements-dev.txt` or `Windows/requirements-build.txt`. Then run the command in the second line of `requirements.lock`; it keeps all other versions. To move the indirect ones to their newest versions, add `--upgrade`. The lock is for Python 3.12, on Windows and Linux.
