"""ci_gitleaks.main removes its scratch folder on every exit path, unless CI_GITLEAKS_KEEP_WORK=1 asks to keep it. Stdlib + pytest only.

Every test points TMPDIR at its own folder, so the real temp folder is never read or written."""

import os
import stat
import subprocess
import sys
import tempfile

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import ci_gitleaks  # noqa: E402


@pytest.fixture
def tmpdir_iso(tmp_path, monkeypatch):
    d = tmp_path / "tmp"
    d.mkdir()
    monkeypatch.setenv("TMPDIR", str(d))
    monkeypatch.setattr(tempfile, "tempdir", None)  # tempfile caches the folder; make it read TMPDIR again
    monkeypatch.delenv("BASE_REF", raising=False)
    monkeypatch.delenv("CI_GITLEAKS_KEEP_WORK", raising=False)
    yield d
    monkeypatch.setattr(tempfile, "tempdir", None)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()

    def run(*a):
        subprocess.run(["git", "-C", str(r), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True, timeout=60)

    run("init", "-q")
    (r / "a.txt").write_text("a")
    run("add", ".")
    run("commit", "-qm", "x")
    return r


def fake(tmp_path, monkeypatch, rc=0, readonly=False):
    b = tmp_path / "fake-gitleaks"
    ro = 'mkdir -p "$2/ro" && echo x > "$2/ro/f" && chmod 444 "$2/ro/f" && chmod 555 "$2/ro"\n' if readonly else ""
    b.write_text(f'#!/bin/sh\n[ "$1" = version ] && {{ echo 8.30.1; exit 0; }}\n{ro}exit {rc}\n')
    b.chmod(0o755)
    monkeypatch.setenv("GITLEAKS_BIN", str(b))


def left(d):
    return sorted(p.name for p in d.iterdir() if p.name.startswith("ci-gitleaks-"))


def test_no_work_folder_is_left_on_success_a_finding_a_refusal_and_an_exception(tmp_path, monkeypatch, tmpdir_iso, repo):
    fake(tmp_path, monkeypatch, rc=0)
    assert ci_gitleaks.main(["--tree", str(repo)]) == 0 and left(tmpdir_iso) == [], "success"
    fake(tmp_path, monkeypatch, rc=1)
    assert ci_gitleaks.main(["--tree", str(repo)]) == 1 and left(tmpdir_iso) == [], "a finding"
    monkeypatch.setenv("GITLEAKS_BIN", str(tmp_path / "no-such-binary"))
    assert ci_gitleaks.main(["--tree", str(repo)]) == 2 and left(tmpdir_iso) == [], "a refusal: the binary does not run"
    fake(tmp_path, monkeypatch, rc=0)
    assert ci_gitleaks.main(["--tree", str(tmp_path / "not-a-git-tree")]) == 2 and left(tmpdir_iso) == [], "a refusal: no file list"
    monkeypatch.delenv("GITLEAKS_BIN")
    monkeypatch.setattr(ci_gitleaks, "fetch_binary", lambda work, fetch=None: (_ for _ in ()).throw(ci_gitleaks.CouldNotRun("no network")))
    assert ci_gitleaks.main(["--tree", str(repo)]) == 2 and left(tmpdir_iso) == [], "a refusal: CouldNotRun from the download"
    fake(tmp_path, monkeypatch, rc=0)

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(ci_gitleaks, "stage_tree", boom)
    with pytest.raises(RuntimeError):
        ci_gitleaks.main(["--tree", str(repo)])
    assert left(tmpdir_iso) == [], "an exception"
    monkeypatch.setattr(ci_gitleaks, "stage_tree", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        ci_gitleaks.main(["--tree", str(repo)])
    assert left(tmpdir_iso) == [], "KeyboardInterrupt"


def test_keep_work_flag_keeps_the_folder_and_names_it_in_one_line(tmp_path, monkeypatch, tmpdir_iso, repo, capsys):
    fake(tmp_path, monkeypatch)
    monkeypatch.setenv("CI_GITLEAKS_KEEP_WORK", "1")
    assert ci_gitleaks.main(["--tree", str(repo)]) == 0
    kept = left(tmpdir_iso)
    assert len(kept) == 1
    named = [ln for ln in capsys.readouterr().out.splitlines() if "kept" in ln.lower() and str(tmpdir_iso / kept[0]) in ln]
    assert len(named) == 1


def test_a_read_only_file_and_folder_inside_do_not_break_the_removal(tmp_path, monkeypatch, tmpdir_iso, repo):
    fake(tmp_path, monkeypatch, readonly=True)
    assert ci_gitleaks.main(["--tree", str(repo)]) == 0
    assert left(tmpdir_iso) == []


def test_removal_refuses_a_path_that_is_not_a_ci_gitleaks_child_of_the_temp_folder(tmp_path, tmpdir_iso):
    victim = tmp_path / "keep-me"
    victim.mkdir()
    for bad in (str(victim), str(tmpdir_iso / "other-x"), str(tmpdir_iso / "ci-gitleaks-a" / "sub"), str(tmpdir_iso)):
        with pytest.raises(ValueError):
            ci_gitleaks.remove_work(bad)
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
    monkeypatch.delenv("CI_GITLEAKS_KEEP_WORK", raising=False)
    monkeypatch.delenv("BASE_REF", raising=False)
    yield real
    monkeypatch.setattr(tempfile, "tempdir", None)


def test_a_symlinked_temp_folder_still_has_its_work_folder_removed(monkeypatch, tmp_path, tmpdir_link, repo):
    fake(tmp_path, monkeypatch)
    assert ci_gitleaks.main(["--tree", str(repo)]) == 0
    assert left(tmpdir_link) == []


def test_a_work_path_that_is_a_symlink_is_refused_and_its_target_is_untouched(tmpdir_iso):
    # the target passes the parent and prefix checks, so only the symlink check can refuse this path
    target = tmpdir_iso / "ci-gitleaks-real"
    target.mkdir()
    (target / "f").write_text("x")
    (target / "f").chmod(0o640)
    target.chmod(0o750)
    link = tmpdir_iso / "ci-gitleaks-link"
    link.symlink_to(target)
    with pytest.raises(ValueError):
        ci_gitleaks.remove_work(str(link))
    assert (
        (target / "f").read_text() == "x"
        and stat.S_IMODE(target.stat().st_mode) == 0o750
        and stat.S_IMODE((target / "f").stat().st_mode) == 0o640
    )
    assert link.is_symlink()


@pytest.mark.parametrize("suffix", ["/", "//", "/."])
def test_a_symlink_work_path_with_a_trailing_separator_is_refused_too(tmpdir_iso, suffix):
    # os.path.islink follows a link when the path ends in a separator, so the unnormalised path used to pass the symlink check and rmtree emptied the target
    target = tmpdir_iso / "ci-gitleaks-real"
    target.mkdir()
    (target / "f").write_text("x")
    link = tmpdir_iso / "ci-gitleaks-link"
    link.symlink_to(target)
    with pytest.raises(ValueError):
        ci_gitleaks.remove_work(str(link) + suffix)
    assert (target / "f").read_text() == "x" and link.is_symlink()


def test_a_real_work_folder_with_a_trailing_separator_is_still_removed(tmpdir_iso):
    work = tempfile.mkdtemp(prefix=ci_gitleaks.WORK_PREFIX)
    open(os.path.join(work, "f"), "w").close()
    ci_gitleaks.remove_work(work + os.sep)
    assert not os.path.exists(work)


def test_an_empty_work_path_is_refused(tmpdir_iso, monkeypatch):
    work = tempfile.mkdtemp(prefix=ci_gitleaks.WORK_PREFIX)
    monkeypatch.chdir(work)  # "" would normalise to "." (the work folder itself)
    with pytest.raises(ValueError):
        ci_gitleaks.remove_work("")
    assert os.path.isdir(work)


@pytest.mark.parametrize("value", ["0", "yes", "true", "", "11"])
def test_only_the_value_1_keeps_the_folder(monkeypatch, tmpdir_iso, capsys, tmp_path, repo, value):
    fake(tmp_path, monkeypatch)
    monkeypatch.setenv("CI_GITLEAKS_KEEP_WORK", value)
    assert ci_gitleaks.main(["--tree", str(repo)]) == 0
    assert left(tmpdir_iso) == [], f"{value!r} must not keep the folder"
    assert "kept" not in capsys.readouterr().out.lower()


@pytest.mark.parametrize("fake_rc, scan_rc", [(0, 0), (1, 1), (7, 2)])
def test_a_cleanup_error_does_not_replace_the_exit_code(monkeypatch, tmpdir_iso, capsys, tmp_path, repo, fake_rc, scan_rc):
    fake(tmp_path, monkeypatch, rc=fake_rc)

    def boom(work):
        raise OSError("cleanup boom")

    monkeypatch.setattr(ci_gitleaks, "remove_work", boom)
    assert ci_gitleaks.main(["--tree", str(repo)]) == scan_rc
    out = [ln for ln in capsys.readouterr().out.splitlines() if "OSError" in ln]
    kept = left(tmpdir_iso)
    assert len(out) == 1 and len(kept) == 1 and str(tmpdir_iso / kept[0]) in out[0], out


def test_the_guard_still_refuses_under_python_O(tmpdir_iso):
    # `assert` is removed by -O; the guard must be an explicit raise. The target passes the parent and prefix checks.
    target = tmpdir_iso / "ci-gitleaks-real"
    target.mkdir()
    (target / "f").write_text("x")
    target.chmod(0o755)
    tmpdir_iso.chmod(0o755)
    tmp_mode = 0o755
    link = tmpdir_iso / "ci-gitleaks-link"
    link.symlink_to(target)
    env = {**os.environ, "TMPDIR": str(tmpdir_iso), "PYTHONPATH": os.path.join(ROOT, "tools")}
    p = subprocess.run(
        [sys.executable, "-O", "-c", "import sys, ci_gitleaks; ci_gitleaks.remove_work(sys.argv[1])", str(link)],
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
    work = tempfile.mkdtemp(prefix=ci_gitleaks.WORK_PREFIX)
    ro = os.path.join(work, "ro")
    os.makedirs(ro)
    os.symlink(str(outside / "secret"), os.path.join(ro, "link-file"))
    os.symlink(str(outside), os.path.join(ro, "link-dir"))
    os.chmod(ro, 0o555)
    ci_gitleaks.remove_work(work)
    assert not os.path.exists(work)
    assert stat.S_IMODE((outside / "secret").stat().st_mode) == 0o644 and stat.S_IMODE(outside.stat().st_mode) == 0o755


def test_the_read_only_retry_never_chmods_the_temp_folder_when_the_work_folder_has_vanished(tmpdir_iso):
    tmpdir_iso.chmod(0o755)
    work = tempfile.mkdtemp(prefix=ci_gitleaks.WORK_PREFIX)
    os.rmdir(work)
    with pytest.raises(OSError):
        ci_gitleaks.remove_work(work)
    assert stat.S_IMODE(tmpdir_iso.stat().st_mode) == 0o755
