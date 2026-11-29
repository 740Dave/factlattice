"""tools/registry_check.py: the registry hand-check before a registry change is installed.

The tool holds no rules of its own: it runs the engine's own boot step on the file (the registry lookup, then `StoreLoader.declare()`, which reads no
root). So the main test is a DIFFERENTIAL one: the same planted registries go through the tool and through the engine's pinned boot verdicts
(`tests/boot_verdicts/af4cfc2.json`, measured through a real server), and the two must agree. The shapes the tool does not judge by design (those the
engine finds only when it reads a root) are named, with the reason, and the list must stay exact.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import registry_check as rc  # noqa: E402

DIR = ROOT / "tests" / "boot_verdicts"
PINNED = json.loads((DIR / "af4cfc2.json").read_text(encoding="utf-8"))
SHAPES = json.loads((DIR / "shapes.json").read_text(encoding="utf-8"))
SECRET_PATH = "/sentinel-path-7f3a/data"
SECRET_VALUE = "sentinel-value-9c1e"

# The shapes whose boot verdict the engine reaches only WHEN A ROOT IS READ or a profile is loaded, so a step that reads no root cannot give it: the
# engine refuses the registry, this tool says ok. THE LIST IS EXACT: a shape that joins it, or leaves it, fails the differential test below.
READS_A_ROOT = {
    "only_file int": "a root's `only_file` is joined to the root's path once the root is found to be a folder",
    "only_file list": "the same, for a list",
    "domain_suffix list": "the suffix is used when the corpus's root is read",
    "profile collision: property key": "the profile a corpus names is loaded when its root is read (the release refuses the registry; this engine fails the corpus)",
    "profile invalid: property_keys": "the same",
    "profile collision: property key, roots list": "the same, in the `roots` form",
}
# AGAINST THE ENGINE THE TOOL RUNS (this tree, through the library boot `config.build_store` with every row's root planted in a folder): the rows on which the
# engine does not answer ok and the tool does. Each is a verdict the engine reaches only when it reads a root or loads a profile. `(engine verdict, reason)`.
READS_A_ROOT_NOW = {
    "only_file int": ("refused", READS_A_ROOT["only_file int"]),
    "only_file list": ("refused", READS_A_ROOT["only_file list"]),
    "domain_suffix list": ("refused", READS_A_ROOT["domain_suffix list"]),
    "profile collision: property key": (
        "failed:badc=corpus-load-error",
        "the profile the corpus names is loaded when its root is read; this engine fails the corpus, it does not refuse the registry",
    ),
    "profile invalid: property_keys": ("failed:badc=corpus-load-error", "the same"),
    "profile collision: property key, roots list": ("failed:badc=corpus-load-error", "the same, in the `roots` form"),
    "profile collision: edge type": ("failed:badc=corpus-load-error", "the same; the release served this corpus"),
    "profile invalid: layer": ("failed:badc=corpus-load-error", "the same; the release served this corpus"),
    "profile invalid: layer, roots list": ("failed:badc=corpus-load-error", "the same; the release served this corpus"),
}
# The one shape the engine refuses through the registry DIGEST it computes when it loads the file (a shape error inside an entry that also fails on an unknown
# key). The tool does not compute the digest, so it reports the corpus as failed (exit 1 either way): the engine refuses, the tool says failed.
HIDDEN_BY_A_KEY_FAILURE = {"roots 5 + unknown": ("refused", "failed:badc=registry-entry-unknown-key")}
# ONE RULE for the rows the engine accepts and never serves: the entry names no usable root (a null, empty or blank root, a root that is not a string,
# `roots: []`, an entry with no root, or a root folder that is missing). The engine boots, the corpus is not served, and the tool says ok.
NOT_SERVED = {
    "roots empty list",
    "roots [] + root",
    "root int",
    "root empty",
    "root blank",
    "root null",
    "path int",
    "path empty",
    "path blank",
    "entry empty dict",
    "only_file int, root missing",
    "path true",
    "root true",
    "root zero",
}


def _planted(label, base):
    """(registry dict, skip reason or None) for one shape: the entry beside a healthy corpus, with {BAD}/{OK} made into plain path strings that are never opened."""
    entry = SHAPES[label]
    if isinstance(entry, dict) and "$profile_dir" in entry:
        return None, "needs the engine's own profile directory, which this tool does not set"
    top = {}
    if isinstance(entry, dict):
        entry = dict(entry)
        top = entry.pop("$registry", {})
        if "$profile" in entry:
            entry.pop("$profile")
            entry["profile"] = str(base / "profile.json")

    def sub(v):
        if isinstance(v, str):
            return v.replace("{BAD}", str(base / "bad")).replace("{OK}", str(base / "ok"))
        if isinstance(v, list):
            return [sub(x) for x in v]
        if isinstance(v, dict):
            return {sub(k): sub(x) for k, x in v.items()}
        return v

    return {"okc": {"root": str(base / "ok"), "domain_suffix": "x.ok"}, "badc": sub(entry), **sub(top)}, None


def _pinned_verdict(label):
    """The engine's boot verdict for one shape as the real-server table records it: refused, failed (corpus and the engine's code; a corpus the release hides
    because its non-boolean `private` makes it private is counted in `private_failed` and its code is the one its named find answers), or ok."""
    row = PINNED[label]
    lst = row["list"]
    if lst["registry_error"]:
        return "refused"
    failed = lst["tables"].get("failed_corpora", [])
    if failed:
        return "failed:" + ",".join(f"{c}={code}" for c, code in failed)
    if lst["private_failed"]:
        return "failed:badc=" + row["find_badc"].split(":")[0]
    return "ok"


def _tool_verdict(tmp_path, capsys, registry):
    f = tmp_path / "registry.json"
    f.write_text(json.dumps(registry), encoding="utf-8")
    code = rc.main([str(f)])
    out = capsys.readouterr().out
    if code == 0:
        return "ok", out
    assert code == 1, out
    if "refused: YES" in out:
        return "refused", out
    return "failed:" + ",".join(f"{ln.split()[0]}={ln.rsplit(': ', 1)[1]}" for ln in out.splitlines() if "fails this corpus" in ln), out


def _differing(tmp_path, capsys):
    """{label: (engine's pinned verdict, the tool's)} for every shape on which they differ; labels that cannot be planted are left out."""
    diffs = {}
    for label in SHAPES:
        reg, why = _planted(label, tmp_path)
        if why:
            continue
        got, _ = _tool_verdict(tmp_path, capsys, reg)
        if got != _pinned_verdict(label):
            diffs[label] = (_pinned_verdict(label), got)
    return diffs


def test_the_tool_agrees_with_the_engines_pinned_boot_verdict_on_every_shape(tmp_path, capsys):
    """Every planted shape of the pinned table (108 rows; the one that needs the engine's own profile directory is left out) is judged by the tool and by
    the engine's pinned verdict from the real server; they agree on all but the named READS_A_ROOT shapes, and on those the engine refuses and the tool says ok."""
    diffs = _differing(tmp_path, capsys)
    assert set(diffs) == set(READS_A_ROOT) | set(HIDDEN_BY_A_KEY_FAILURE), (
        sorted(set(diffs) ^ (set(READS_A_ROOT) | set(HIDDEN_BY_A_KEY_FAILURE))),
        diffs,
    )
    for label, (pinned, got) in diffs.items():
        assert (pinned, got) == HIDDEN_BY_A_KEY_FAILURE.get(label, ("refused", "ok")), (label, pinned, got)
    planted = [k for k in SHAPES if _planted(k, tmp_path)[1] is None]
    assert len(planted) == len(SHAPES) - 1 and len(planted) - len(diffs) >= 100


@pytest.mark.parametrize(
    "label",
    [
        "roots null",
        "root elem str ok",
        "roots string",
        "roots int",
        "entry int",
        "entry null",
        "entry list",
        "entry string",
        "private yes",
        "private 1",
        "private null",
        "private list",
        "blank root + unknown",
        "named unknown (roots path)",
        "control: root",
        "control: roots",
    ],
)
def test_named_shape_agrees_with_the_engine(tmp_path, capsys, label):
    """The shapes the repair brief names (entry shape, null roots, a bare-string root, a non-boolean private, an unknown key, a blank root, a `${name}`
    with no table), each by name, so a renamed row is a failure and not a silent drop."""
    assert label in SHAPES, f"row {label!r} is gone from the pinned table"
    reg, why = _planted(label, tmp_path)
    assert why is None
    got, out = _tool_verdict(tmp_path, capsys, reg)
    assert got == _pinned_verdict(label), (label, got, out)


def test_every_pinned_refusal_and_every_pinned_key_failure_is_reported(tmp_path, capsys):
    """Not only agreement on the whole: each row the pinned table refuses, or fails on a key or a named root, is a non-zero exit with its corpus named."""
    n = 0
    for label in SHAPES:
        want = _pinned_verdict(label)
        reg, why = _planted(label, tmp_path)
        if why or want == "ok" or want.startswith("failed:corpus") or label in READS_A_ROOT or label in HIDDEN_BY_A_KEY_FAILURE:
            continue
        got, out = _tool_verdict(tmp_path, capsys, reg)
        assert got == want, (label, out)
        if got == "refused":
            assert "badc - the engine refuses the whole registry" in out or "entry" in label or "named" in label, (label, out)
        n += 1
    assert n >= 40, n


def test_output_names_corpora_but_prints_no_path_or_value(tmp_path, capsys):
    reg = {
        "good-one": {"roots": [{"path": SECRET_PATH}]},
        "bare": {"roots": [SECRET_PATH]},
        "nulled": {"roots": None},
        "typo": {"roots": [{"path": SECRET_PATH}], "privat": SECRET_VALUE},
    }
    got, out = _tool_verdict(tmp_path, capsys, reg)
    assert got == "refused"
    assert "bare - the engine refuses" in out and "nulled - the engine refuses" in out
    assert "good-one" not in out
    for secret in (SECRET_PATH, SECRET_VALUE, str(tmp_path), os.path.expanduser("~"), str(ROOT)):
        assert secret not in out
    got, out = _tool_verdict(tmp_path, capsys, {"typo": reg["typo"]})
    assert got == "failed:typo=registry-entry-unknown-key"
    assert SECRET_VALUE not in out and SECRET_PATH not in out and str(ROOT) not in out


def test_clean_registry_exits_0(tmp_path, capsys):
    got, out = _tool_verdict(
        tmp_path, capsys, {"a": {"roots": [{"path": SECRET_PATH}]}, "b": {"root": SECRET_PATH, "private": True}, "c": {"owner_note": "x"}}
    )
    assert got == "ok" and "entries: 3 refused: no, failed corpora: 0" in out


def test_no_root_is_read(tmp_path, capsys, monkeypatch):
    """The step the tool runs never opens a root: a real folder is registered, and every disk probe on it, and the loader's read and start, are made to fail."""
    folder = tmp_path / "real-root"
    folder.mkdir()
    (folder / "x.lts").write_text("x", encoding="utf-8")
    seen = []
    for name in ("isdir", "isfile", "exists"):
        real = getattr(os.path, name)
        monkeypatch.setattr(
            os.path, name, lambda p, _r=real, _n=name: seen.append((_n, str(p))) or _r(p) if str(folder) in str(p) else _r(p)
        )
    import factlattice_engine.bootload as bl

    for meth in ("run_blocking", "start", "_read", "_load_one"):
        monkeypatch.setattr(bl.StoreLoader, meth, lambda *a, **k: pytest.fail("the tool read a root"))
    real_scandir = os.scandir
    monkeypatch.setattr(
        os, "scandir", lambda p=".", *a, **k: pytest.fail("a root was listed") if str(folder) in str(p) else real_scandir(p, *a, **k)
    )
    got, _ = _tool_verdict(tmp_path, capsys, {"a": {"roots": [{"path": str(folder)}]}, "b": {"root": str(folder)}})
    assert got == "ok"
    assert seen == []


def test_unreadable_file_exits_2(tmp_path, capsys):
    assert rc.main([str(tmp_path / "no-such-file.json")]) == 2
    assert "cannot read registry: FileNotFoundError" in capsys.readouterr().out


def test_non_json_and_non_object_files_exit_2(tmp_path, capsys):
    f = tmp_path / "r.json"
    f.write_text("{not json " + SECRET_VALUE, encoding="utf-8")
    assert rc.main([str(f)]) == 2
    out = capsys.readouterr().out
    assert "cannot read registry: JSONDecodeError" in out and SECRET_VALUE not in out
    f.write_text("[1, 2]", encoding="utf-8")
    assert rc.main([str(f)]) == 2
    assert "top level is not an object" in capsys.readouterr().out


def test_wrong_argument_count_exits_2(capsys):
    assert rc.main([]) == 2
    assert rc.main(["a", "b", "c"]) == 2
    assert "usage:" in capsys.readouterr().out


def test_a_checkout_without_the_engine_exits_2_and_never_falls_back(tmp_path, capsys, monkeypatch):
    """The engine is already imported in this process, from the repository: asking for another folder must still be refused, not answered by it."""
    f = tmp_path / "r.json"
    f.write_text("{}", encoding="utf-8")
    empty = tmp_path / "empty-checkout"
    empty.mkdir()
    monkeypatch.setattr(sys, "path", list(sys.path))
    assert rc.main([str(f), str(empty)]) == 2
    out = capsys.readouterr().out
    assert "cannot be imported from the checkout given" in out and "control" not in out
    assert str(empty) not in out and str(ROOT) not in out and "Traceback" not in out


def test_broken_control_exits_3_and_judges_nothing(tmp_path, capsys, monkeypatch):
    """The engine's step is made to accept everything: the planted refusals are no longer refused, so the control fails, and the file is not read."""
    monkeypatch.setattr(rc, "_declare", lambda eng, path: rc._load_engine(ROOT)[3].LtsStore())
    f = tmp_path / "r.json"
    f.write_text(json.dumps({"bad-one": {"roots": None}}), encoding="utf-8")
    assert rc.main([str(f)]) == 3
    out = capsys.readouterr().out
    assert "CONTROL FAILED" in out and "c-null-roots" in out and "entries:" not in out and "bad-one" not in out
    assert rc.main([str(tmp_path / "no-such-file.json")]) == 3  # the control runs before the file is read


def test_a_step_that_refuses_everything_also_fails_the_control(tmp_path, capsys, monkeypatch):
    def refuse(eng, path):
        raise TypeError

    monkeypatch.setattr(rc, "_declare", refuse)
    f = tmp_path / "r.json"
    f.write_text("{}", encoding="utf-8")
    assert rc.main([str(f)]) == 3
    assert "c-clean" in capsys.readouterr().out


def test_a_step_that_fails_the_wrong_corpus_fails_the_control(tmp_path, capsys, monkeypatch):
    real = rc._declare

    def wrong(eng, path):
        store = real(eng, path)
        store.fail("someone-else", "registry-entry-unknown-key", None, False, None)
        return store

    monkeypatch.setattr(rc, "_declare", wrong)
    f = tmp_path / "r.json"
    f.write_text("{}", encoding="utf-8")
    assert rc.main([str(f)]) == 3


def test_default_checkout_is_the_repository_holding_the_script():
    src = (ROOT / "tools" / "registry_check.py").read_text(encoding="utf-8")
    assert "~" not in src and "/Users/" not in src
    assert "Path(__file__).resolve().parent.parent" in src


def test_runs_as_a_script_under_isolated_python(tmp_path):
    f = tmp_path / "registry.json"
    f.write_text(json.dumps({"good-one": {"root": SECRET_PATH}, "bad-one": {"roots": None}}), encoding="utf-8")
    p = subprocess.run(
        [sys.executable, "-I", str(ROOT / "tools" / "registry_check.py"), str(f)], capture_output=True, text=True, timeout=120
    )
    assert p.returncode == 1, p.stdout + p.stderr
    assert "bad-one - the engine refuses the whole registry" in p.stdout
    assert str(ROOT) not in p.stdout and SECRET_PATH not in p.stdout
    assert "engine: judged from the repository holding this tool" in p.stdout


def _engine_now(tmp_path):
    """{label: this tree's verdict through the library boot (`config.build_store`, the same path the server's blocking boot takes)}, from the repository's own
    driver run in a child process with a scratch HOME and state, mapped to the tool's three words."""
    work = tmp_path / "engine-now"
    (work / "cwd").mkdir(parents=True)
    (work / "home").mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FACTLATTICE_", "LTS_"))}
    env.update(PYTHONPATH=str(ROOT), HOME=str(work / "home"), TMPDIR=str(work))
    p = subprocess.run(
        [sys.executable, "-P", str(DIR / "library_driver.py"), str(DIR / "shapes.json")],
        cwd=str(work / "cwd"),
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert p.returncode == 0, p.stderr[-500:]
    raw = json.loads(p.stdout.strip().splitlines()[-1])
    out = {}
    for label, v in raw.items():
        v = v.replace(" (OK NOT SERVED)", "")
        out[label] = "refused" if v == "registry-error" else ("failed:badc=" + v.split(":")[1] if v.startswith("failed:") else "ok")
    return raw, out


def test_the_tool_agrees_with_the_engine_it_runs_on_every_shape(tmp_path, capsys, monkeypatch):
    """Second differential: the tool against THIS tree's engine through the library boot (every row's root planted in a real folder, so a verdict the engine
    reaches on a root read is reached). The disagreements are exactly READS_A_ROOT_NOW, each with the engine's verdict and a reason."""
    raw, engine = _engine_now(tmp_path)
    assert set(engine) == set(SHAPES)
    diffs = {}
    for label in SHAPES:
        entry = SHAPES[label]
        if isinstance(entry, dict) and "$profile_dir" in entry:
            pdir = tmp_path / "pdir"
            pdir.mkdir(exist_ok=True)
            for name, text in entry["$profile_dir"].items():
                (pdir / name).write_text(text, encoding="utf-8")
            monkeypatch.setenv("FACTLATTICE_PROFILE_DIR", str(pdir))
            entry = {k: v for k, v in entry.items() if k != "$profile_dir"}
            SHAPES_ROW = dict(SHAPES, **{label: entry})
            monkeypatch.setattr(sys.modules[__name__], "SHAPES", SHAPES_ROW)
        reg, why = _planted(label, tmp_path)
        assert why is None
        f = tmp_path / "registry.json"
        f.write_text(json.dumps(reg), encoding="utf-8")
        code = rc.main([str(f)])
        out = capsys.readouterr().out
        monkeypatch.delenv("FACTLATTICE_PROFILE_DIR", raising=False)
        if code == 3:
            got = "control-failed"  # a bad engine profile directory makes this engine refuse EVERY registry, including the plain one the control plants
        elif code == 0:
            got = "ok"
        else:
            got = (
                "refused"
                if "refused: YES" in out
                else "failed:"
                + ",".join(f"{ln.split()[0]}={ln.rsplit(': ', 1)[1]}" for ln in out.splitlines() if "fails this corpus" in ln)
            )
        if got != engine[label]:
            diffs[label] = (engine[label], got)
    named = dict(READS_A_ROOT_NOW)
    named["engine profile directory: layer disagreement"] = ("refused", "control-failed")
    expected = {k: (v[0], "control-failed" if k.startswith("engine profile") else "ok") for k, v in named.items()}
    expected.update(HIDDEN_BY_A_KEY_FAILURE)
    assert diffs == expected, diffs
    assert all(reason for _, reason in READS_A_ROOT_NOW.values())


def test_the_rows_counted_ok_without_a_served_corpus_are_named_by_one_rule(tmp_path):
    """The engine accepts the registry and serves no corpus from the `badc` entry on these rows (`none` or `no-roots`), and the tool, which reads no root,
    says ok. They are exactly NOT_SERVED; none of them is a refusal or a failure."""
    raw, engine = _engine_now(tmp_path)
    unserved = {k for k, v in raw.items() if v.startswith(("none", "no-roots"))}
    assert unserved == NOT_SERVED, sorted(unserved ^ NOT_SERVED)
    assert all(engine[k] == "ok" for k in NOT_SERVED)


def test_an_engine_that_fails_to_import_with_any_exception_exits_2_with_one_line(tmp_path):
    """A half-edited checkout: its package holds a SyntaxError. Run as a child (the engine is already imported in this process): one line, the class
    name, exit 2, no traceback and no path."""
    checkout = tmp_path / "half-edited"
    for pkg in ("factlattice", "factlattice_engine"):
        (checkout / pkg).mkdir(parents=True)
    (checkout / "factlattice" / "__init__.py").write_text("def broken(:\n", encoding="utf-8")
    (checkout / "factlattice_engine" / "__init__.py").write_text("", encoding="utf-8")
    reg = tmp_path / "r.json"
    reg.write_text("{}", encoding="utf-8")
    p = subprocess.run(
        [sys.executable, "-I", str(ROOT / "tools" / "registry_check.py"), str(reg), str(checkout)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert p.returncode == 2, p.stdout + p.stderr
    assert p.stdout.strip() == "engine: cannot be imported from the checkout given (SyntaxError)", p.stdout
    assert p.stderr == "" and "Traceback" not in p.stdout
    assert str(tmp_path) not in p.stdout and str(ROOT) not in p.stdout


def test_the_tool_passes_the_engines_registry_guard():
    """The repository-wide guard scan (`tests/_registry_guard.py`) finds nothing in the tool: the registry variable is read by the engine's resolver alone."""
    from tests import _registry_guard as guard

    assert [r for r in guard.scan_ast_tree(ROOT) if r[0] == "tools/registry_check.py"] == []
