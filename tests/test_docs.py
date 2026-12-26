"""The documents for users must name what is really in the program."""

import re
from pathlib import Path

import pytest

from loudstream_core import __version__

ROOT = Path(__file__).parents[1]
GUIDES = ["GUIDE.md", "GUIDE_ita.md"]
PAGES = ["README.md", "README_ita.md", "SECURITY.md", "docs/README.md", "docs/RELEASE.md",
         *(f"docs/{g}" for g in GUIDES)]
_SOURCE = "\n".join(p.read_text(encoding="utf-8") for p in [
    ROOT / "src" / "LoudStream.py", *(ROOT / "src" / "loudstream_gui").rglob("*.py")])
_LABELS = [
    "+ Add Stream", "💾 Save as…", "💾 Overwrite", "📂 Open file…", "⚙", "▶", "Global recipients",
    "SMTP Host", "Port", "Security", "Username", "Password", "✉ Send test email", "Send alerts by email",
    "✓ Apply",
    "Enable alerts (only while LoudStream is monitoring)", "✉ Email alerts: ON while LoudStream is open",
    "Keep LoudStream running (start after login and after a crash)", "⚠ ALERT EMAILS ARE FAILING",
    "Go on without a window (when the window is closed)", "▦ Overview", "▤ Meters", "⧉ New window",
    "Silence threshold (LUFS)", "Report after a continuous problem of (seconds)",
    "Also report if one stereo channel is silent for a minute"]


@pytest.mark.parametrize("label", _LABELS)
def test_guides_use_the_labels_of_the_window(label):
    assert label in _SOURCE
    for guide in GUIDES:
        assert f"**{label}**" in (ROOT / "docs" / guide).read_text(encoding="utf-8"), guide


def test_changelog_starts_with_the_current_version():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(r"^## (\S+)", text, re.M)[1] == __version__


@pytest.mark.parametrize("name", PAGES)
def test_links_to_files_work(name):
    page = ROOT / name
    for target in re.findall(r"\]\((?!https?:|#)([^)#]+)", page.read_text(encoding="utf-8")):
        assert (page.parent / target).exists(), target
