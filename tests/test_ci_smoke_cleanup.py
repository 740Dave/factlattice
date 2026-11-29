"""ci_smoke.main removes its scratch folder on every exit path, unless CI_SMOKE_KEEP_WORK=1 asks to keep it. Stdlib + pytest only.

Every test points TMPDIR at its own folder, so the real temp folder is never read or written."""

import json
import os
import stat
import subprocess
import sys
import tempfile

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import ci_smoke  # noqa: E402

GOOD = {
    "tool": "lts_selfcheck",
    "success": True,
    "refused": False,
    "call_context": {"corpus_config": {"source": "example"}},
    "result": {"success": True, "verdict": "PASS", "passed": 62, "failed": 0},
}


@pytest.fixture
def tmpdir_iso(tmp_path, monkeypatch):
    d = tmp_path / "tmp"
    d.mkdir()
    monkeypatch.setenv("TMPDIR", str(d))
    monkeypatch.setattr(tempfile, "tempdir", None)  # tempfile caches the folder; make it read TMPDIR again
    monkeypatch.delenv("CI_SMOKE_KEEP_WORK", raising=False)
    monkeypatch.setattr(ci_smoke, "MODULES", ("factlattice",))
    yield d
    monkeypatch.setattr(tempfile, "tempdir", None)


def fake_run(monkeypatch, out=None, rc=0, exc=None, readonly=False):
    class Done:
        returncode = rc
        stdout = json.dumps(GOOD) if out is None else out
        stderr = ""

    def run(cmd, env=None, **k):
        if exc:
            raise exc
        if readonly:
            ro = os.path.join(os.path.dirname(env["HOME"]), "ro")
            os.makedirs(ro)
            with open(os.path.join(ro, "f"), "w") as fh:
                fh.write("x")
            os.chmod(os.path.join(ro, "f"), 0o444)
            os.chmod(ro, 0o555)
        return Done()

    monkeypatch.setattr(ci_smoke.subprocess, "run", run)


def left(d):
    return sorted(p.name for p in d.iterdir() if p.name.startswith("ci-smoke-"))


def test_no_scratch_folder_is_left_on_success_a_failure_and_an_exception(monkeypatch, tmpdir_iso):
    fake_run(monkeypatch)
    assert ci_smoke.main() == 0 and left(tmpdir_iso) == [], "success"
    fake_run(monkeypatch, rc=3)
    assert ci_smoke.main() == 1 and left(tmpdir_iso) == [], "selfcheck exit non-zero"
    fake_run(monkeypatch, out="not json")
    assert ci_smoke.main() == 1 and left(tmpdir_iso) == [], "output is not JSON"
    fake_run(monkeypatch, out=json.dumps({**GOOD, "call_context": {"corpus_config": {"source": "env"}}}))
    assert ci_smoke.main() == 1 and left(tmpdir_iso) == [], "wrong registry source"
    fake_run(monkeypatch, exc=subprocess.TimeoutExpired("x", 1))
    with pytest.raises(subprocess.TimeoutExpired):
        ci_smoke.main()
    assert left(tmpdir_iso) == [], "an exception"
    fake_run(monkeypatch, exc=KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        ci_smoke.main()
    assert left(tmpdir_iso) == [], "KeyboardInterrupt"


def test_keep_work_flag_keeps_the_folder_and_names_it_in_one_line(monkeypatch, tmpdir_iso, capsys):
    fake_run(monkeypatch)
    monkeypatch.setenv("CI_SMOKE_KEEP_WORK", "1")
    assert ci_smoke.main() == 0
    kept = left(tmpdir_iso)
    assert len(kept) == 1
    named = [ln for ln in capsys.readouterr().out.splitlines() if "kept" in ln.lower() and str(tmpdir_iso / kept[0]) in ln]
    assert len(named) == 1


def test_a_read_only_file_and_folder_inside_do_not_break_the_removal(monkeypatch, tmpdir_iso):
    fake_run(monkeypatch, readonly=True)
    assert ci_smoke.main() == 0
    assert left(tmpdir_iso) == []


def test_removal_refuses_a_path_that_is_not_a_ci_smoke_child_of_the_temp_folder(tmp_path, tmpdir_iso):
    victim = tmp_path / "keep-me"
    victim.mkdir()
    for bad in (str(victim), str(tmpdir_iso / "other-x"), str(tmpdir_iso / "ci-smoke-a" / "sub"), str(tmpdir_iso)):
        with pytest.raises(ValueError):
            ci_smoke.remove_work(bad)
    assert victim.is_dir()


@pytest.fixture
def tmpdir_link(tmp_path, monkeypatch):
    """TMPDIR is a SYMLINK to a real folder (the default macOS shape: /var is a link to /private/var)."""
    real = tmp_path / "real-tmp"
    real.mkdir()
    link = tmp_path / "link-tmp"
    link.symlink_to(real)
    monkeypatch.setenv("TMPDIR", str(link))
    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.delenv("CI_SMOKE_KEEP_WORK", raising=False)
    monkeypatch.setattr(ci_smoke, "MODULES", ("factlattice",))
    yield real
    monkeypatch.setattr(tempfile, "tempdir", None)


def test_a_symlinked_temp_folder_still_has_its_work_folder_removed(monkeypatch, tmp_path, tmpdir_link):
    fake_run(monkeypatch)
    assert ci_smoke.main() == 0
    assert left(tmpdir_link) == []


def test_a_work_path_that_is_a_symlink_is_refused_and_its_target_is_untouched(tmpdir_iso):
    # the target passes the parent and prefix checks, so only the symlink check can refuse this path
    target = tmpdir_iso / "ci-smoke-real"
    target.mkdir()
    (target / "f").write_text("x")
    (target / "f").chmod(0o640)
    target.chmod(0o750)
    link = tmpdir_iso / "ci-smoke-link"
    link.symlink_to(target)
    with pytest.raises(ValueError):
        ci_smoke.remove_work(str(link))
    assert (
        (target / "f").read_text() == "x"
        and stat.S_IMODE(target.stat().st_mode) == 0o750
        and stat.S_IMODE((target / "f").stat().st_mode) == 0o640
    )
    assert link.is_symlink()


@pytest.mark.parametrize("suffix", ["/", "//", "/."])
def test_a_symlink_work_path_with_a_trailing_separator_is_refused_too(tmpdir_iso, suffix):
    # os.path.islink follows a link when the path ends in a separator, so the unnormalised path used to pass the symlink check and rmtree emptied the target
    target = tmpdir_iso / "ci-smoke-real"
    target.mkdir()
    (target / "f").write_text("x")
    link = tmpdir_iso / "ci-smoke-link"
    link.symlink_to(target)
    with pytest.raises(ValueError):
        ci_smoke.remove_work(str(link) + suffix)
    assert (target / "f").read_text() == "x" and link.is_symlink()


def test_a_real_work_folder_with_a_trailing_separator_is_still_removed(tmpdir_iso):
    work = tempfile.mkdtemp(prefix=ci_smoke.WORK_PREFIX)
    open(os.path.join(work, "f"), "w").close()
    ci_smoke.remove_work(work + os.sep)
    assert not os.path.exists(work)


def test_an_empty_work_path_is_refused(tmpdir_iso, monkeypatch):
    work = tempfile.mkdtemp(prefix=ci_smoke.WORK_PREFIX)
    monkeypatch.chdir(work)  # "" would normalise to "." (the work folder itself)
    with pytest.raises(ValueError):
        ci_smoke.remove_work("")
    assert os.path.isdir(work)


@pytest.mark.parametrize("value", ["0", "yes", "true", "", "11"])
def test_only_the_value_1_keeps_the_folder(monkeypatch, tmpdir_iso, capsys, value):
    fake_run(monkeypatch)
    monkeypatch.setenv("CI_SMOKE_KEEP_WORK", value)
    assert ci_smoke.main() == 0
    assert left(tmpdir_iso) == [], f"{value!r} must not keep the folder"
    assert "kept" not in capsys.readouterr().out.lower()


@pytest.mark.parametrize("fake_rc, scan_rc", [(0, 0), (3, 1)])
def test_a_cleanup_error_does_not_replace_the_exit_code(monkeypatch, tmpdir_iso, capsys, fake_rc, scan_rc):
    fake_run(monkeypatch, rc=fake_rc)

    def boom(work):
        raise OSError("cleanup boom")

    monkeypatch.setattr(ci_smoke, "remove_work", boom)
    assert ci_smoke.main() == scan_rc
    out = [ln for ln in capsys.readouterr().out.splitlines() if "OSError" in ln]
    kept = left(tmpdir_iso)
    assert len(out) == 1 and len(kept) == 1 and str(tmpdir_iso / kept[0]) in out[0], out


def test_the_guard_still_refuses_under_python_O(tmpdir_iso):
    # `assert` is removed by -O; the guard must be an explicit raise. The target passes the parent and prefix checks.
    target = tmpdir_iso / "ci-smoke-real"
    target.mkdir()
    (target / "f").write_text("x")
    target.chmod(0o755)
    tmpdir_iso.chmod(0o755)
    tmp_mode = 0o755
    link = tmpdir_iso / "ci-smoke-link"
    link.symlink_to(target)
    env = {**os.environ, "TMPDIR": str(tmpdir_iso), "PYTHONPATH": os.path.join(ROOT, "tools")}
    p = subprocess.run(
        [sys.executable, "-O", "-c", "import sys, ci_smoke; ci_smoke.remove_work(sys.argv[1])", str(link)],
        env=env,
        cwd=str(tmpdir_iso),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert p.returncode != 0 and "ValueError" in p.stderr, p.stderr
    assert (
        (target / "f").read_text() == "x"
        and stat.S_IMODE(target.stat().st_mode) == 0o755
        and stat.S_IMODE(tmpdir_iso.stat().st_mode) == tmp_mode
    )


def test_the_read_only_retry_never_chmods_a_symlink_target_outside_the_work_folder(tmp_path, tmpdir_iso):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_text("s")
    (outside / "secret").chmod(0o644)
    outside.chmod(0o755)
    work = tempfile.mkdtemp(prefix=ci_smoke.WORK_PREFIX)
    ro = os.path.join(work, "ro")
    os.makedirs(ro)
    os.symlink(str(outside / "secret"), os.path.join(ro, "link-file"))
    os.symlink(str(outside), os.path.join(ro, "link-dir"))
    os.chmod(ro, 0o555)
    ci_smoke.remove_work(work)
    assert not os.path.exists(work)
    assert stat.S_IMODE((outside / "secret").stat().st_mode) == 0o644 and stat.S_IMODE(outside.stat().st_mode) == 0o755


def test_the_read_only_retry_never_chmods_the_temp_folder_when_the_work_folder_has_vanished(tmpdir_iso):
    tmpdir_iso.chmod(0o755)
    work = tempfile.mkdtemp(prefix=ci_smoke.WORK_PREFIX)
    os.rmdir(work)
    with pytest.raises(OSError):
        ci_smoke.remove_work(work)
    assert stat.S_IMODE(tmpdir_iso.stat().st_mode) == 0o755
