"""SIGTERM during ci_gitleaks / ci_smoke still removes the work folder, and the exit code is 143 (or the code of a handler that was already set).

Part 1 runs REAL child processes. In the tool phase the parent sends the SIGTERM. In the delete phase the child sends it to itself at three DISTINCT moments
of the removal: at its first unlink, at its 1000th unlink (mid-walk) and at the rmdir of the work folder itself (the last step). Each child's work folder holds
2,000 files. All children run at once; the whole module takes 3.6-4.3 s when run serially (measured), and a child that hangs fails only its own case, naming the hang.

Part 2 runs in this process and puts the signal into the narrow gaps deterministically, from a hook (never by timing): inside install, inside release, and
during the removal, plus the previous handler raising in each phase. Every child and every test points TMPDIR at its own folder under pytest's tmp_path, so the
real temp folder is never read or written. Stdlib + pytest only."""

import concurrent.futures
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import ci_gitleaks  # noqa: E402
import ci_smoke  # noqa: E402

TOOLS = ("ci_gitleaks", "ci_smoke")

CHILD = r"""
import os, signal, sys, time
sys.path.insert(0, sys.argv[1])
tool_name, mode, prev, marker = sys.argv[2:6]
tool = __import__(tool_name)

def note(*a):
    with open(marker, "a") as fh:
        fh.write("handler\n")

if prev == "chain":
    signal.signal(signal.SIGTERM, note)
elif prev == "exit7":
    def h(s, f):
        note()
        sys.exit(7)
    signal.signal(signal.SIGTERM, h)
elif prev == "ign":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)

def body(*a):
    work = a[-1]
    for d in range(20):
        os.makedirs(os.path.join(work, "d%d" % d))
        for i in range(100):
            open(os.path.join(work, "d%d" % d, "f%d" % i), "w").close()
    print("READY " + work, flush=True)
    if mode == "tool":
        time.sleep(30)
    elif mode == "ign":
        time.sleep(0.4)
    else:
        moment = mode.split("-")[1]
        real_unlink, real_rmdir, n = os.unlink, os.rmdir, [0]
        def hit():
            os.kill(os.getpid(), signal.SIGTERM)
        def unlink(*x, **k):
            n[0] += 1
            if (moment == "first" and n[0] == 1) or (moment == "mid" and n[0] == 1000):
                hit()
            return real_unlink(*x, **k)
        def rmdir(*x, **k):
            if moment == "last" and x[0] == work:
                hit()
            return real_rmdir(*x, **k)
        os.unlink, os.rmdir = unlink, rmdir
    return 0

if tool_name == "ci_gitleaks":
    tool.scan = body
    sys.exit(tool.main(["--tree", "."]))
tool.MODULES = ()
tool.selfcheck = body
sys.exit(tool.main())
"""

CASES = {  # id -> (mode, previous handler, expected rc, expected handler calls)
    "tool-phase": ("tool", "none", 143, 0),
    "delete-first-unlink": ("delete-first", "none", 143, 0),
    "delete-mid-walk": ("delete-mid", "none", 143, 0),
    "delete-last-rmdir": ("delete-last", "none", 143, 0),
    "chain-tool-phase": ("tool", "chain", 143, 1),
    "chain-delete-phase": ("delete-mid", "chain", 143, 1),
    "exit7-tool-phase": ("tool", "exit7", 7, 1),
    "exit7-delete-phase": ("delete-mid", "exit7", 7, 1),
    "ignored": ("ign", "ign", 0, 0),
}


def expect(p, prefix):
    """-> the first line the child prints that starts with prefix (the tool prints its own lines too)."""
    for line in p.stdout:
        if line.startswith(prefix):
            return line.strip()
    raise AssertionError(f"child ended before printing {prefix!r}: {p.stderr.read()[-400:]}")


def run_case(base, tool, case):
    mode, prev, rc, calls = CASES[case]
    tmp = base / f"{tool}-{case}"
    tmp.mkdir()
    marker = tmp / "marker"
    env = {**os.environ, "TMPDIR": str(tmp)}
    p = subprocess.Popen(
        [sys.executable, "-c", CHILD, os.path.join(ROOT, "tools"), tool, mode, prev, str(marker)],
        env=env,
        cwd=str(tmp),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    hung = []

    def kill_hung():
        hung.append(True)
        p.kill()

    killer = threading.Timer(60, kill_hung)  # our own child only, by its handle; the only guard against a hang
    killer.start()
    try:
        work = expect(p, "READY ").split(" ", 1)[1].strip()
        if mode == "ign":
            time.sleep(0.1)
        if mode in ("tool", "ign"):
            p.send_signal(signal.SIGTERM)
        out, err = p.communicate()
    except BaseException as e:
        if hung:
            raise AssertionError(
                f"{tool} {case}: the child HUNG and was killed after 60 s (a slow disk, or the guard never ended the run)"
            ) from e
        raise
    finally:
        killer.cancel()
        if p.poll() is None:
            p.kill()
            p.wait()
    seen = marker.read_text().count("handler") if marker.exists() else 0
    return {
        "rc": p.returncode,
        "work": work,
        "gone": not os.path.exists(work),
        "calls": seen,
        "err": err,
        "want_rc": rc,
        "want_calls": calls,
    }


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    base = tmp_path_factory.mktemp("term")
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(TOOLS) * len(CASES)) as ex:
        futs = {(t, c): ex.submit(run_case, base, t, c) for t in TOOLS for c in CASES}
        out = {}
        for k, f in futs.items():
            try:
                out[k] = f.result()
            except BaseException as e:  # a hung or broken child fails its own case only
                out[k] = e
        return out


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("case", list(CASES))
def test_sigterm_removes_the_work_folder_and_exits_143_or_the_handlers_own_code(results, tool, case):
    r = results[(tool, case)]
    if isinstance(r, BaseException):
        raise r
    assert r["rc"] == r["want_rc"], r["err"][-400:]
    assert r["gone"], f"work folder left: {r['work']}"
    assert r["calls"] == r["want_calls"], "a pre-set handler is called once (chained), or never when there is none"


def test_the_two_shared_blocks_are_byte_identical():
    def block(name):
        s = open(os.path.join(ROOT, "tools", name + ".py")).read()
        i, j = s.index("# --- shared work-folder block"), s.index("# --- end shared block ---")
        return s[i:j]

    assert block("ci_gitleaks") == block("ci_smoke")
    assert "def remove_work" in block("ci_gitleaks")


@pytest.fixture
def term_state(tmp_path, monkeypatch):
    d = tmp_path / "tmp"
    d.mkdir()
    monkeypatch.setenv("TMPDIR", str(d))
    monkeypatch.setattr(tempfile, "tempdir", None)
    saved = signal.getsignal(signal.SIGTERM)
    yield d
    for m in (ci_gitleaks, ci_smoke):  # a failing test must not leave the guard installed for the next one
        m._TERM.update(phase=None, prev=None, pending=None, fired=False)
    signal.signal(signal.SIGTERM, saved)
    monkeypatch.setattr(tempfile, "tempdir", None)


def sentinel(signum, frame):
    pass


def patched_main(tool, monkeypatch):
    if tool == "ci_gitleaks":
        monkeypatch.setattr(ci_gitleaks, "scan", lambda a, w: 0)
        return lambda: ci_gitleaks.main(["--tree", "."])
    monkeypatch.setattr(ci_smoke, "MODULES", ())
    monkeypatch.setattr(ci_smoke, "selfcheck", lambda w: 0)
    return ci_smoke.main


@pytest.mark.parametrize("tool", TOOLS)
def test_the_previous_handler_is_restored_after_a_normal_run(term_state, monkeypatch, tool):
    signal.signal(signal.SIGTERM, sentinel)
    assert patched_main(tool, monkeypatch)() == 0
    assert signal.getsignal(signal.SIGTERM) is sentinel
    assert [p for p in term_state.iterdir()] == []


@pytest.mark.parametrize("tool", TOOLS)
def test_the_previous_handler_is_restored_when_the_tool_raises(term_state, monkeypatch, tool):
    signal.signal(signal.SIGTERM, sentinel)
    mod = ci_gitleaks if tool == "ci_gitleaks" else ci_smoke
    patched_main(tool, monkeypatch)
    monkeypatch.setattr(mod, "scan" if tool == "ci_gitleaks" else "selfcheck", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        (lambda: mod.main(["--tree", "."]) if tool == "ci_gitleaks" else mod.main())()
    assert signal.getsignal(signal.SIGTERM) is sentinel


@pytest.mark.parametrize("tool", TOOLS)
def test_an_ignored_sigterm_is_left_alone(term_state, monkeypatch, tool):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    mod = ci_gitleaks if tool == "ci_gitleaks" else ci_smoke
    seen = []
    patched_main(tool, monkeypatch)
    monkeypatch.setattr(
        mod, "scan" if tool == "ci_gitleaks" else "selfcheck", lambda *a: seen.append(signal.getsignal(signal.SIGTERM)) or 0
    )
    (lambda: mod.main(["--tree", "."]) if tool == "ci_gitleaks" else mod.main())()
    assert seen == [signal.SIG_IGN] and signal.getsignal(signal.SIGTERM) is signal.SIG_IGN


@pytest.mark.parametrize("tool", TOOLS)
def test_nothing_is_installed_off_the_main_thread(term_state, tool):
    mod = ci_gitleaks if tool == "ci_gitleaks" else ci_smoke
    signal.signal(signal.SIGTERM, sentinel)
    out = []
    t = threading.Thread(target=lambda: out.append(mod.term_guard_install()))
    t.start()
    t.join(10)
    assert out == [False] and signal.getsignal(signal.SIGTERM) is sentinel


@pytest.mark.parametrize("tool", TOOLS)
def test_remove_work_called_alone_leaves_the_handler_alone(term_state, tool):
    mod = ci_gitleaks if tool == "ci_gitleaks" else ci_smoke
    signal.signal(signal.SIGTERM, sentinel)
    work = tempfile.mkdtemp(prefix=mod.WORK_PREFIX)
    mod.remove_work(work)
    assert not os.path.exists(work) and signal.getsignal(signal.SIGTERM) is sentinel


# ---- part 2: in-process, the signal is put into a gap by a hook ----

MODS = {"ci_gitleaks": ci_gitleaks, "ci_smoke": ci_smoke}
KEEP = {"ci_gitleaks": "CI_GITLEAKS_KEEP_WORK", "ci_smoke": "CI_SMOKE_KEEP_WORK"}


def term():
    os.kill(os.getpid(), signal.SIGTERM)


def make_prev(calls, exc=None):
    def prev(signum, frame):
        calls.append(signum)
        if exc is not None:
            raise exc

    return prev


def stub_tool(tool, monkeypatch, fn):
    """Replace the tool's scan step (and, for ci_smoke, its module list). -> a function that runs the tool's main."""
    mod = MODS[tool]
    if tool == "ci_smoke":
        monkeypatch.setattr(mod, "MODULES", ())
    monkeypatch.setattr(mod, "scan" if tool == "ci_gitleaks" else "selfcheck", fn)
    return (lambda: mod.main(["--tree", "."])) if tool == "ci_gitleaks" else mod.main


def hook_signal(monkeypatch, when):
    """Wrap signal.signal once: when(handler) -> 'before' or 'after' sends a SIGTERM to this process before/after the real call (one shot)."""
    real, armed = signal.signal, [True]

    def hooked(sig, handler):
        at = when(handler) if armed else None
        if at == "before":
            armed.clear()
            term()
        result = real(sig, handler)
        if at == "after":
            armed.clear()
            term()
        return result

    monkeypatch.setattr(signal, "signal", hooked)


@pytest.mark.parametrize("tool", TOOLS)
def test_a_signal_right_after_the_handler_is_installed_still_reaches_the_previous_handler(term_state, monkeypatch, tool):
    mod, calls = MODS[tool], []
    prev = make_prev(calls)
    signal.signal(signal.SIGTERM, prev)
    hook_signal(monkeypatch, lambda h: "after" if h is mod._on_term else None)
    with pytest.raises(SystemExit) as e:
        mod.term_guard_install()
    assert e.value.code == 143 and calls == [signal.SIGTERM], (e.value.code, calls)
    mod.term_guard_release()
    assert signal.getsignal(signal.SIGTERM) is prev, "the previous handler must be back"


@pytest.mark.parametrize("tool", TOOLS)
def test_a_signal_just_before_the_handler_is_restored_still_reaches_the_previous_handler(term_state, monkeypatch, tool):
    mod, calls = MODS[tool], []
    prev = make_prev(calls)
    signal.signal(signal.SIGTERM, prev)
    assert mod.term_guard_install()
    hook_signal(monkeypatch, lambda h: "before" if h is prev else None)
    with pytest.raises(SystemExit) as e:
        mod.term_guard_release()
    assert e.value.code == 143 and calls == [signal.SIGTERM], (e.value.code, calls)
    assert signal.getsignal(signal.SIGTERM) is prev
    term_calls = len(calls)
    mod.term_guard_release()  # already released: nothing more happens
    assert len(calls) == term_calls


@pytest.mark.parametrize("tool", TOOLS)
def test_a_previous_handler_that_raises_propagates_from_the_tool_phase(term_state, monkeypatch, tool):
    prev = make_prev([], RuntimeError("prev handler"))
    signal.signal(signal.SIGTERM, prev)
    run = stub_tool(tool, monkeypatch, lambda *a: term() or 0)
    with pytest.raises(RuntimeError, match="prev handler"):
        run()
    assert list(term_state.iterdir()) == [] and signal.getsignal(signal.SIGTERM) is prev


@pytest.mark.parametrize("tool", TOOLS)
def test_a_previous_handler_that_raises_propagates_from_the_delete_phase_and_is_not_reported_as_a_failed_removal(
    term_state, monkeypatch, capsys, tool
):
    calls = []
    prev = make_prev(calls, RuntimeError("prev handler"))
    signal.signal(signal.SIGTERM, prev)
    run = stub_tool(tool, monkeypatch, lambda *a: 0)
    real_rmtree = shutil.rmtree
    monkeypatch.setattr(shutil, "rmtree", lambda *a, **k: (term(), real_rmtree(*a, **k))[1])  # the signal lands inside the removal
    with pytest.raises(RuntimeError, match="prev handler"):
        run()
    assert calls == [signal.SIGTERM] and list(term_state.iterdir()) == [], "the folder is removed and the handler ran once"
    assert "could not remove" not in capsys.readouterr().out
    assert signal.getsignal(signal.SIGTERM) is prev


@pytest.mark.parametrize("tool", TOOLS)
def test_a_second_signal_while_unwinding_is_ignored(term_state, tool):
    mod, calls = MODS[tool], []
    signal.signal(signal.SIGTERM, make_prev(calls))
    assert mod.term_guard_install()
    with pytest.raises(SystemExit):
        mod._on_term(signal.SIGTERM, None)
    assert mod._on_term(signal.SIGTERM, None) is None and calls == [signal.SIGTERM]
    mod.term_guard_release()


@pytest.mark.parametrize("tool", TOOLS)
def test_a_signal_recorded_in_the_delete_phase_is_not_re_delivered_when_one_already_unwound(term_state, monkeypatch, tool):
    mod, calls = MODS[tool], []
    signal.signal(signal.SIGTERM, make_prev(calls))
    assert mod.term_guard_install()
    with pytest.raises(SystemExit):
        mod._on_term(signal.SIGTERM, None)  # the tool-phase signal: the exit is already in flight
    work = tempfile.mkdtemp(prefix=mod.WORK_PREFIX)
    real_rmtree = shutil.rmtree
    monkeypatch.setattr(shutil, "rmtree", lambda *a, **k: (term(), real_rmtree(*a, **k))[1])
    mod.remove_work(work)
    mod.term_guard_release()  # must neither raise nor call the previous handler a second time
    assert calls == [signal.SIGTERM] and not os.path.exists(work)


@pytest.mark.parametrize("tool", TOOLS)
def test_the_guard_is_installed_before_the_work_folder_is_created(term_state, monkeypatch, tool):
    mod, seen = MODS[tool], []
    signal.signal(signal.SIGTERM, sentinel)
    real = tempfile.mkdtemp
    monkeypatch.setattr(
        tempfile, "mkdtemp", lambda *a, **k: (seen.append(signal.getsignal(signal.SIGTERM) is mod._on_term), real(*a, **k))[1]
    )
    stub_tool(tool, monkeypatch, lambda *a: 0)()
    assert seen == [True]
    assert signal.getsignal(signal.SIGTERM) is sentinel


@pytest.mark.parametrize("tool", TOOLS)
def test_the_previous_handler_is_restored_when_the_folder_is_kept(term_state, monkeypatch, tool):
    signal.signal(signal.SIGTERM, sentinel)
    monkeypatch.setenv(KEEP[tool], "1")
    assert stub_tool(tool, monkeypatch, lambda *a: 0)() == 0
    assert len(list(term_state.iterdir())) == 1, "the kept folder"
    assert signal.getsignal(signal.SIGTERM) is sentinel


@pytest.mark.parametrize("tool", TOOLS)
def test_the_previous_handler_is_restored_when_the_folder_cannot_be_created(term_state, monkeypatch, tool):
    signal.signal(signal.SIGTERM, sentinel)
    monkeypatch.setattr(tempfile, "mkdtemp", lambda *a, **k: (_ for _ in ()).throw(OSError("no space")))
    with pytest.raises(OSError):
        stub_tool(tool, monkeypatch, lambda *a: 0)()
    assert signal.getsignal(signal.SIGTERM) is sentinel
