#!/usr/bin/env python3
"""CI check `smoke`: the packages import on the Python that runs this, and `lts_selfcheck` passes through the engine's tool door
(`python -m factlattice_engine call lts_selfcheck --json`) against the BUILT-IN EXAMPLE REGISTRY.

    ci_smoke.py            exit 0 pass; 1 fail (the failing step is named); never reads or writes the real registry or state

The selfcheck runs with a fresh scratch HOME and state/backup dirs and an environment built from a short list of named variables (no
FACTLATTICE_* variable passes), and the result must say `source: example` (a smoke that quietly used a real registry would be a
different test). The registry variables are not named in this file: only factlattice/registry.py may name them (tests/_registry_guard.py).
"""
import importlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading

MODULES = (
    "factlattice",
    "factlattice.parser",
    "factlattice.authoring",
    "factlattice.selfcheck",
    "factlattice_engine",
    "factlattice_engine.server",
    "factlattice_engine.analytics",
    "factlattice_engine.lint",
    "factlattice_engine.render",
    "factlattice_engine.reviewer",
    "factlattice_engine.selfcheck",
)


def fail(msg):
    print(f"[ci_smoke] FAIL: {msg}", flush=True)
    return 1


WORK_PREFIX = "ci-smoke-"


# --- shared work-folder block: keep byte-identical in tools/ci_gitleaks.py and tools/ci_smoke.py (tests/test_ci_work_term.py compares them) ---
# SIGTERM (what a step runner sends on a timeout) skips a `finally`, so the work folder would leak. A guard turns it into an exit, following a reviewed design
# from a sibling project. It is installed only on the main thread and only while the work folder is live; SIG_IGN is left alone; a Python handler that is
# already set is CHAINED to (called first, never replaced). Two phases:
#   tool phase:   SIGTERM calls the previous handler, then raises SystemExit(143), so the `finally` runs and removes the folder;
#   delete phase: (all of remove_work) SIGTERM is only RECORDED and the removal runs to completion; the previous handler is then restored and a recorded
#                 signal is re-delivered the same way (previous handler, then 143).
# The previous handler is restored on every exit. The guard is installed BEFORE mkdtemp, so there is no start gap. Install sets the state before the
# handler, and release restores the handler before it clears the state, so a signal in either gap still reaches the previous handler. Release counts as the
# delete phase only from its first statement (the phase switch) on, and runs OUTSIDE the caller's cleanup `except`: an exception from re-delivering the signal
# propagates. remove_work enters the delete phase but does not end it: the caller must call term_guard_release() afterwards, as main() does.
# KNOWN LIMITS. (1) A signal in the few instructions between mkdtemp returning and the name being held, or between the tool returning and remove_work
# starting, still skips the removal. (2) SCOPE: these guarantees hold for the tools run as commands, the way the queue runs them. A program that calls main()
# in its own process, with its own SIGTERM handler, can, if a SIGTERM lands at the start of release (before the phase switch), be left with this guard's
# handler installed and later SIGTERMs swallowed.
_TERM = {"phase": None, "prev": None, "pending": None, "fired": False}


def _on_term(signum, frame):
    if _TERM["phase"] == "delete":
        _TERM["pending"] = signum
        return
    if _TERM["fired"]:  # already unwinding: a second signal must not interrupt the `finally`
        return
    _TERM["fired"] = True
    if callable(_TERM["prev"]):
        _TERM["prev"](signum, frame)  # a handler that exits (sys.exit(7)) keeps its own code
    raise SystemExit(143)


def term_guard_install():
    """Install the guard; -> True if it is now installed. Does nothing off the main thread, when SIGTERM is ignored, when a non-Python handler is set, or when
    already installed."""
    if _TERM["phase"] is not None or threading.current_thread() is not threading.main_thread():
        return False
    prev = signal.getsignal(signal.SIGTERM)
    if prev is signal.SIG_IGN or prev is None:
        return False
    _TERM.update(phase="tool", prev=prev, pending=None, fired=False)  # state first: a signal right after the next line must find it
    try:  # the except below stays: a direct caller (not main, whose release clears the state anyway) would otherwise keep a state with no handler
        signal.signal(signal.SIGTERM, _on_term)
    except BaseException:
        if signal.getsignal(signal.SIGTERM) is not _on_term:
            _TERM.update(phase=None, prev=None, pending=None, fired=False)
        raise
    return True


def term_guard_release():
    """Restore the previous handler (every exit) and re-deliver a signal recorded during the delete phase: previous handler, then SystemExit(143)."""
    if _TERM["phase"] is None or threading.current_thread() is not threading.main_thread():
        return
    _TERM["phase"] = "delete"  # a signal from here on is only recorded
    prev = _TERM["prev"]
    if signal.getsignal(signal.SIGTERM) is _on_term:
        signal.signal(signal.SIGTERM, prev)  # the handler first; the state is cleared after
    pending, fired = _TERM["pending"], _TERM["fired"]
    _TERM.update(phase=None, prev=None, pending=None, fired=False)
    if pending is not None and not fired:
        if callable(prev):
            prev(pending, None)
        raise SystemExit(143)


def remove_work(work):
    """Remove the scratch folder `work` (the path mkdtemp returned). The path is NORMALISED first (trailing separators and `.` parts dropped, as
    os.path.normpath does) and every check and the removal use that one string: `os.path.islink("link/")` follows the link, so the unnormalised path passed
    the symlink check and the removal emptied the link's target. Raises ValueError for an empty path, any path that is not a DIRECT child of the temp folder
    whose name starts with the prefix, or that is a symlink. Read-only files and folders (a clone's objects can be) are made writable and the removal
    retried; only real entries inside `work` are ever chmodded, never the temp folder and never a symlink or its target. Runs as the guard's delete phase;
    the caller's term_guard_release() ends it (so a re-delivered signal is not raised from here)."""
    if _TERM["phase"] == "tool" and threading.current_thread() is threading.main_thread():
        _TERM["phase"] = "delete"
    if not work:
        raise ValueError(f"refusing to remove {work!r}")
    work = os.path.normpath(work)
    real = os.path.realpath(work)
    parent, name = os.path.split(real)
    if not (parent == os.path.realpath(tempfile.gettempdir()) and name.startswith(WORK_PREFIX) and not os.path.islink(work)):
        raise ValueError(f"refusing to remove {work!r}")

    def inside(p):  # a real entry (not a symlink) at or below the work folder's real path
        rp = os.path.realpath(p)
        return not os.path.islink(p) and (rp == real or rp.startswith(real + os.sep))

    def writable(func, path, exc):  # rmtree's onexc/onerror: make the entry and its folder writable, then retry once
        fixed = False
        for p in (os.path.dirname(path), path):
            if inside(p):
                try:
                    os.chmod(p, 0o700)
                    fixed = True
                except OSError:
                    pass
        if not fixed:
            raise exc if isinstance(exc, BaseException) else exc[1]
        func(path)

    kw = {"onexc": lambda f, p, e: writable(f, p, e)} if sys.version_info >= (3, 12) else {"onerror": lambda f, p, e: writable(f, p, e)}
    shutil.rmtree(work, **kw)


# --- end shared block ---


def main():
    print(f"[ci_smoke] python {sys.version.split()[0]} at {sys.executable}", flush=True)
    for m in MODULES:
        try:
            importlib.import_module(m)
        except Exception as e:  # any import-time failure is red, with the module named
            return fail(f"import {m}: {type(e).__name__}: {e}")
    print(f"[ci_smoke] imported {len(MODULES)} modules", flush=True)
    scratch = None
    try:
        term_guard_install()  # before mkdtemp: no start gap; inside the try so the `finally` always restores the handler
        scratch = tempfile.mkdtemp(prefix=WORK_PREFIX)
        return selfcheck(scratch)
    finally:  # every exit path: success, a failure, an exception, KeyboardInterrupt, SIGTERM
        try:
            if scratch is None:
                pass
            elif os.environ.get("CI_SMOKE_KEEP_WORK") == "1":
                print(f"[ci_smoke] kept scratch folder (CI_SMOKE_KEEP_WORK=1): {scratch}", flush=True)
            else:
                try:
                    remove_work(scratch)
                except Exception as e:  # a failed cleanup must not replace the tool's own exit code
                    print(f"[ci_smoke] could not remove {scratch}: {type(e).__name__}", flush=True)
        finally:
            term_guard_release()


def selfcheck(scratch):
    env = {  # explicit, literal reads only (the registry guard rejects a whole-environment copy)
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
        "LANG": os.environ.get("LANG", ""),
        "LC_ALL": os.environ.get("LC_ALL", ""),
        "TMPDIR": os.environ.get("TMPDIR", ""),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    env = {k: v for k, v in env.items() if v}
    for var, sub in (("HOME", "home"), ("FACTLATTICE_STATE_DIR", "st"), ("FACTLATTICE_BACKUP_DIR", "bk"), ("LTS_ENGINE_STATE_DIR", "lt")):
        env[var] = os.path.join(scratch, sub)
        os.makedirs(env[var])
    cmd = [sys.executable, "-m", "factlattice_engine", "call", "lts_selfcheck", "--json"]
    p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=300)
    if p.returncode != 0:
        return fail(f"`{' '.join(cmd[1:])}` exit {p.returncode}: {(p.stdout + p.stderr)[-600:]}")
    try:
        d = json.loads(p.stdout)
    except ValueError as e:
        return fail(f"selfcheck output is not JSON ({e}): {p.stdout[:300]}")
    src = d.get("call_context", {}).get("corpus_config", {}).get("source")
    if d.get("tool") != "lts_selfcheck" or d.get("success") is not True or d.get("refused") is not False:
        return fail(f"selfcheck did not succeed: success={d.get('success')} refused={d.get('refused')} tool={d.get('tool')}")
    r = d.get("result") or {}
    if r.get("success") is not True or r.get("verdict") != "PASS" or r.get("failed") != 0 or not r.get("passed"):
        return fail(f"selfcheck result: success={r.get('success')} verdict={r.get('verdict')} passed={r.get('passed')} failed={r.get('failed')}")
    if src != "example":
        return fail(f"selfcheck ran against registry source {src!r}, not the built-in example registry")
    print(f"[ci_smoke] lts_selfcheck PASS ({r['passed']} cases) on the built-in example registry", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
