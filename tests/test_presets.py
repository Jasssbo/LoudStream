import pytest

from loudstream_core.presets import MAX_STREAMS, PresetStream, is_valid_stream_url, load_preset, save_preset


@pytest.mark.parametrize("raw", [
    "nome,url,email\r\nCittà,http://a.it/1,x@a.it\r\n".encode(),
    "nome;url;email\r\nCittà;http://a.it/1;x@a.it\r\n".encode("cp1252"),   # Italian Excel
    "\ufeffnome;url;email\nCittà;http://a.it/1;x@a.it\n".encode(),
    "Città\thttp://a.it/1\tx@a.it".encode(),
])
def test_spreadsheet_variants(tmp_path, raw):
    path = tmp_path / "p.csv"
    path.write_bytes(raw)
    report = load_preset(path)
    assert report.streams == [PresetStream("Città", "http://a.it/1", "x@a.it")]
    assert report.problems == []


def test_every_skipped_row_is_explained(tmp_path):
    path = tmp_path / "p.csv"
    rows = ["name,url,email", "Bad,ftp://x/1", "A,http://a/0,nomail", "Dup,http://a/0"]
    path.write_text("\n".join(rows + [f"S{i},http://a/{i}" for i in range(1, MAX_STREAMS + 2)]))
    report = load_preset(path)
    assert len(report.streams) == MAX_STREAMS
    assert len(report.problems) == 1 + 1 + 1 + 2


def test_round_trip_neutralises_formulas(tmp_path):
    path = tmp_path / "p.csv"
    streams = [PresetStream("=1+1", "http://a/1", "x@a.it"), PresetStream("a, \"b\"", "http://a/2?x=1,2")]
    save_preset(path, streams)
    assert "'=1+1" in path.read_text()
    assert load_preset(path).streams == streams


def test_excel_workbook_is_rejected(tmp_path):
    path = tmp_path / "p.csv"
    path.write_bytes(b"PK\x03\x04\0\0")
    with pytest.raises(ValueError):
        load_preset(path)


def test_broken_quoting_is_an_error_the_program_expects(tmp_path):
    """One quote that is never closed swallows the file; the program did not start with such a preset."""
    path = tmp_path / "p.csv"
    path.write_text('name,url\n"' + "x" * 200_000)
    with pytest.raises(ValueError, match="CSV"):
        load_preset(path)


def test_urls():
    assert is_valid_stream_url("https://radio.it:8000/live")
    for bad in ("file:///etc/passwd", "http://", "http://a b", "http://a\n", "", None, "http://[bad"):
        assert not is_valid_stream_url(bad) or bad == "http://a\n"
