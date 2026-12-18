import json

from formpilot.cli import main
from tests.conftest import CMS_855I, EDGE_CASE


def test_inspect_prints_outline(capsys):
    assert main(["inspect", str(CMS_855I)]) == 0
    out = capsys.readouterr().out
    assert "26 pages, 513 fields (344 text, 167 checkbox, 2 signature)" in out
    assert "  B. PRACTICE LOCATION INFORMATION  [p13-14, 27 fields, +12 cont.]  <copyable>" in out
    assert "4/E#table1: table_row, 12 slots x 4 fields, p16" in out
    assert "23 Yes/No pairs" in out


def test_inspect_writes_json(tmp_path, capsys):
    out = tmp_path / "cms.json"
    assert main(["inspect", str(CMS_855I), "--json", str(out)]) == 0
    data = json.loads(out.read_text())
    assert len(data["fields"]) == 513
    assert data["fingerprint"].startswith("v1:")


def test_rejects_pdf_without_fields(tmp_path, capsys):
    import pymupdf

    flat = tmp_path / "flat.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 50), "no fields here")
    doc.save(flat)
    assert main(["inspect", str(flat)]) == 2
    assert "no fillable form fields" in capsys.readouterr().err


# --------------------------------------------------------------------------- compile and calls


def test_compile_dry_run_makes_no_calls(capsys, tmp_path):
    assert main(["compile", str(EDGE_CASE), "--dry-run", "--dump", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "part  1: 1/A,1/B" in out and "No API calls made." in out
    assert {p.name for p in tmp_path.iterdir()} >= {"system.md", "form.md", "part-01.md"}


def test_compile_without_credentials(monkeypatch, capsys, tmp_path):
    import formpilot.compile.cli as compile_cli

    monkeypatch.setattr(compile_cli, "has_credentials", lambda: False)
    assert main(["compile", str(EDGE_CASE), "--db", str(tmp_path / "x.db")]) == 2
    assert "ant auth login" in capsys.readouterr().err
    assert not (tmp_path / "x.db").exists()


def test_compile_and_list_calls(monkeypatch, capsys, tmp_path):
    import formpilot.compile.cli as compile_cli
    import formpilot.compile.client as client_module
    from tests.fakes.anthropic_client import FakeClient, blank_everything

    monkeypatch.setattr(compile_cli, "has_credentials", lambda: True)
    monkeypatch.setattr(client_module, "make_client", lambda: FakeClient(blank_everything))
    db, out = tmp_path / "f.db", tmp_path / "m.json"
    assert main(["compile", str(EDGE_CASE), "--db", str(db), "--out", str(out), "--only", "3"]) == 0
    text = capsys.readouterr().out
    assert "Mapping #1: draft" in text and "API calls: 1" in text
    assert json.loads(out.read_text())["form_name"] == "edge-case-test-form"

    assert main(["calls", "--db", str(db)]) == 0
    listing = capsys.readouterr().out
    assert "compile" in listing and "1 calls, estimated $" in listing
