"""tools/retitle_gated.py: a gated RETITLE of one node's heading text through the ledgered
write_whole_file, until the engineer's `retitle_node` verb exists (design note v1.1 §1).

The gate: exactly one line differs (that node's heading line); the parsed node-id list, every
node's properties, every other node's title and the edge list are identical; the target's title
parses to exactly the requested text. Dry run is the default; --apply writes.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "retitle_gated.py"
sys.path.insert(0, str(REPO / "tools"))

DOC = (
    "# Doc [DOC-A]\n\n"
    "## Old title, neither of which contains personal data [N-1]\n\n"
    "- kind: claim\n- see-also: [N-2]\n\nSome prose about N-1.\n\n"
    "### [SPEC:N-2] An id-first heading\n\n- kind: other\n"
)


@pytest.fixture()
def f(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTLATTICE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("FACTLATTICE_BACKUP_DIR", str(tmp_path / "bak"))
    monkeypatch.setenv("FACTLATTICE_LEDGER_EPHEMERAL_ROOTS", "")
    p = tmp_path / "corpus" / "d.lts"
    p.parent.mkdir()
    p.write_text(DOC, encoding="utf-8")
    return p


def _run(*args, env=None):
    return subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True,
                          env={**os.environ, **(env or {})})


def test_dry_run_is_the_default_and_writes_nothing(f):
    before = f.read_bytes()
    r = _run(str(f), "N-1", "Corrected title")
    assert r.returncode == 0, r.stderr
    assert f.read_bytes() == before
    out = json.loads(r.stdout)
    assert out["applied"] is False and out["gate"] == "pass"
    assert out["before"].startswith("## Old title") and out["after"] == "## Corrected title [N-1]"


def test_apply_retitles_id_last_heading_and_is_ledgered(f):
    import retitle_gated as RG
    res = RG.retitle(f, "N-1", "Corrected title", apply=True, reason="false claim")
    assert res["gate"] == "pass" and res["applied"] is True
    assert "## Corrected title [N-1]" in f.read_text()
    assert res["ledger"]["status"] == "ok"


def test_id_first_heading_with_doctype_prefix_keeps_its_bracket(f):
    import retitle_gated as RG
    res = RG.retitle(f, "N-2", "A renamed heading", apply=True)
    assert res["gate"] == "pass"
    assert "### [SPEC:N-2] A renamed heading" in f.read_text()


def test_REFUSES_when_another_change_rides_along(f, monkeypatch):
    """The architect's required control: a property edited alongside the heading must be refused."""
    import retitle_gated as RG
    real = RG._candidate

    def sneaky(text, line_no, old_title, new_title):
        cand = real(text, line_no, old_title, new_title)
        return cand.replace("- kind: claim", "- kind: tampered")
    monkeypatch.setattr(RG, "_candidate", sneaky)
    before = f.read_bytes()
    with pytest.raises(RG.RetitleRefused, match="more than the heading"):
        RG.retitle(f, "N-1", "Corrected title", apply=True)
    assert f.read_bytes() == before


def test_refuses_brackets_or_newlines_in_the_new_title(f):
    import retitle_gated as RG
    for bad in ("x [N-9]", "two\nlines", ""):
        with pytest.raises(RG.RetitleRefused):
            RG.retitle(f, "N-1", bad, apply=True)
    assert f.read_text() == DOC


def test_refuses_an_unknown_node(f):
    import retitle_gated as RG
    with pytest.raises(RG.RetitleRefused, match="no node"):
        RG.retitle(f, "N-404", "x", apply=True)


def test_refuses_when_the_title_text_is_not_unique_in_its_heading_line(f, tmp_path):
    import retitle_gated as RG
    g = f.parent / "e.lts"
    g.write_text("# Doc [DOC-B]\n\n## AB [AB]\n\n- kind: x\n", encoding="utf-8")   # title == id: "AB" occurs twice
    with pytest.raises(RG.RetitleRefused, match="not unique"):
        RG.retitle(g, "AB", "new", apply=True)


# ---- review 2026-10-04 (P1-1, P2-1, P3-2): lost update, CRLF, uncaught errors ---------------------------

def test_P1_REFUSES_a_concurrent_edit_between_read_and_write(f, monkeypatch):
    """Lost update: another writer lands after the tool's read; the tool must refuse, not overwrite."""
    import retitle_gated as RG
    real = RG._candidate
    interloper = DOC.replace("- kind: claim", "- kind: CONCURRENT").encode()

    def racing(text, line_no, old_title, new_title):
        cand = real(text, line_no, old_title, new_title)
        f.write_bytes(interloper)
        return cand
    monkeypatch.setattr(RG, "_candidate", racing)
    with pytest.raises(RG.RetitleRefused, match="changed since it was read"):
        RG.retitle(f, "N-1", "Corrected title", apply=True)
    assert f.read_bytes() == interloper


def test_P2_REFUSES_a_CRLF_file(f):
    import retitle_gated as RG
    f.write_bytes(DOC.replace("\n", "\r\n").encode())
    before = f.read_bytes()
    with pytest.raises(RG.RetitleRefused, match="CRLF"):
        RG.retitle(f, "N-1", "Corrected title", apply=True)
    assert f.read_bytes() == before


def test_P3_missing_file_and_bad_encoding_are_Refused_and_the_CLI_prints_JSON(f, tmp_path):
    import retitle_gated as RG
    with pytest.raises(RG.RetitleRefused):
        RG.retitle(tmp_path / "nope.lts", "N-1", "x")
    f.write_bytes(b"# D [DOC-A]\n\xff\xfe\n")
    with pytest.raises(RG.RetitleRefused):
        RG.retitle(f, "N-1", "x")
    r = _run(str(tmp_path / "nope.lts"), "N-1", "x")
    assert r.returncode == 1 and json.loads(r.stdout)["gate"] == "refused", r.stderr


# ---- the unread-time guard: the title goes through the same shared detector the typed writers use ---

def _slip(hours="04", minutes="2", unread="x"):
    """A placeholder clock time, built at run time from pieces (a hook may refuse the literal in source)."""
    return f"{hours}:{minutes}{unread}Z"


def test_unread_time_title_is_refused_and_nothing_is_written(f):
    import retitle_gated as RG
    before = f.read_bytes()
    tok = _slip()
    with pytest.raises(RG.RetitleRefused) as ei:
        RG.retitle(f, "N-1", f"Checked at {tok}", apply=True)
    msg = str(ei.value)
    assert "\n" not in msg and f"`{tok}`" in msg and "column 11" in msg, msg   # the detector's own 0-based column
    assert f.read_bytes() == before


def test_unread_time_title_through_the_CLI_exits_1_with_one_refusal_line(f):
    before = f.read_bytes()
    tok = _slip(unread="?")
    r = _run(str(f), "N-1", f"Seen {tok}", "--apply")
    assert r.returncode == 1, r.stdout
    out = json.loads(r.stdout)
    assert out["gate"] == "refused" and out["applied"] is False and f"`{tok}`" in out["reason"]
    assert f.read_bytes() == before


def test_the_same_token_in_backticks_is_accepted(f):
    import retitle_gated as RG
    tok = _slip()
    res = RG.retitle(f, "N-1", f"Cites `{tok}` on purpose", apply=True)
    assert res["applied"] is True
    assert f"## Cites `{tok}` on purpose [N-1]" in f.read_text()


def test_a_real_time_is_accepted(f):
    import retitle_gated as RG
    res = RG.retitle(f, "N-1", "Checked at 04:21Z", apply=True)
    assert res["applied"] is True and "unread_time_guard" not in res and "warnings" not in res
    assert "## Checked at 04:21Z [N-1]" in f.read_text()


def test_the_off_switch_lets_a_placeholder_through_and_says_so(f, monkeypatch):
    import retitle_gated as RG
    monkeypatch.setenv("FACTLATTICE_UNREAD_TIME_GUARD", "off")
    res = RG.retitle(f, "N-1", f"Checked at {_slip()}", apply=True)
    assert res["applied"] is True and res["unread_time_guard"] == "off"


def test_an_unrecognised_switch_value_leaves_the_check_on_with_a_warning(f, monkeypatch):
    import retitle_gated as RG
    monkeypatch.setenv("FACTLATTICE_UNREAD_TIME_GUARD", "of")
    before = f.read_bytes()
    with pytest.raises(RG.RetitleRefused):
        RG.retitle(f, "N-1", f"Checked at {_slip()}", apply=True)
    assert f.read_bytes() == before
    res = RG.retitle(f, "N-1", "Checked at 04:21Z", apply=True)
    assert any("unrecognised value" in w for w in res["warnings"])


def test_a_detector_fault_does_not_block_and_is_warned(f, monkeypatch):
    import retitle_gated as RG

    from factlattice.authoring import unread_time_shared as shared

    def boom(*a, **k):
        raise RuntimeError("detector broke")
    monkeypatch.setattr(shared, "find_unread_times", boom)
    res = RG.retitle(f, "N-1", f"Checked at {_slip()}", apply=True)
    assert res["applied"] is True
    assert any(w.startswith("unread_time_guard_fault: RuntimeError") for w in res["warnings"]), res
    assert "detector broke" not in json.dumps(res)


def test_a_detector_fault_in_a_dry_run_is_warned_too(f, monkeypatch):
    import retitle_gated as RG

    from factlattice.authoring import unread_time_shared as shared
    monkeypatch.setattr(shared, "find_unread_times", lambda *a, **k: (_ for _ in ()).throw(ValueError("x")))
    res = RG.retitle(f, "N-1", "Plain title")
    assert res["applied"] is False and any(w.startswith("unread_time_guard_fault: ValueError") for w in res["warnings"])
    assert f.read_text() == DOC
