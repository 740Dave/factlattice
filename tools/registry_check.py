#!/usr/bin/env python3
"""The registry hand-check before a registry change is installed: asks the engine whether it would boot on a registry file.

usage: python3 -I tools/registry_check.py <registry.json> [<engine checkout>]   (default checkout: the repository holding this script)

It holds no rules of its own. It runs the first, memory-only step of the engine's own boot on the file: the engine's own registry reader
(`factlattice.registry.resolved_entries`, the public reader of a registry file, which reads and expands it) and `StoreLoader.declare()` (what the server runs before it serves
anything). Two verdicts come out of that step, and both are reported by corpus id:
  refused  the engine would refuse the WHOLE registry at boot (it enters registry-error mode and serves no corpus): an entry or a root of a
           wrong shape, for example `roots: null` or a bare-string root;
  failed   the engine would fail that corpus alone: an unknown key (`privat`), or a `${name}` that names no entry of the `named_roots` table.
Before judging the file it runs a positive control: planted registries the engine is known to refuse, to fail and to accept are judged by the
same step, and if any is judged otherwise the tool exits 3 and judges nothing.
Prints counts, corpus ids and the engine's own failure codes or exception class names: never a path or a value from the file. The corpus ids
it names include private ones, so read the output before pasting it anywhere public.
Exit 0 = the engine's boot step accepts every entry, 1 = it refuses the registry or fails a corpus, 2 = usage, unreadable file, or no engine
that can be imported from the checkout, 3 = the control failed.

WHAT THIS COVERS: everything the engine decides about a registry before it reads one root. WHAT IT DOES NOT: it does not check that a root
exists, is reachable, is readable or holds a `.lts` file, and it never opens one (a root can be on a drive that hangs). What the engine finds
only when it reads a root (a corpus whose root is missing, a profile that does not load, a `domain_suffix` or `only_file` of the wrong type that is used
when the root is read, a file that cannot be read) is not judged here. A corpus that has no usable root (a null, empty or blank root, a root that is not
a string, `roots: []`, an entry with no root at all, or a root that is never read) is reported ok: the engine accepts the registry and simply never serves
that corpus, so a clean result does not mean every corpus will be served.
One more gap: the server also computes a digest of the registry when it loads the file, and that can refuse the whole registry for a shape error that sits
inside an entry which also fails on an unknown key. This tool does not compute it (the engine reserves the registry variable, which that lookup reads, to its
resolver), so it reports such an entry as a failed corpus, not as a refused registry: still exit 1, but a milder wording.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

NAMED_ROOTS_KEY = "named_roots"  # only used to split the table from the entries when naming a corpus; the engine decides what it means

# Planted registries and the verdict the engine must give each. They cover each way the step can answer: refused for a bare-string root, for
# `roots: null` and for a `roots` that is no list; failed for an unknown key and for a `${name}` with no table; accepted for a plain root.
CONTROLS = {
    "c-null-roots": ({"roots": None}, "refused"),
    "c-bare-root": ({"roots": ["/planted/a"]}, "refused"),
    "c-roots-str": ({"roots": "nope"}, "refused"),
    "c-key": ({"roots": [{"path": "/planted/a"}], "privat": True}, "failed"),
    "c-named": ({"roots": [{"path": "${nowhere}/x"}]}, "failed"),
    "c-clean": ({"roots": [{"path": "/planted/a"}], "private": False}, "ok"),
}


class EngineUnavailable(Exception):
    """The engine could not be imported from the checkout asked for."""


def _load_engine(checkout):
    """The engine modules, imported from `checkout` and from nowhere else: a package that resolves outside it is refused, never used."""
    root = Path(checkout).resolve()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from factlattice import registry
        from factlattice_engine import bootload, config, store
    except Exception as exc:  # noqa: BLE001 -- a half-edited checkout can fail to import with any exception (a SyntaxError, say); name its class only
        raise EngineUnavailable(type(exc).__name__) from None
    for mod in (registry, config, bootload, store):
        if not Path(mod.__file__).resolve().is_relative_to(root):
            raise EngineUnavailable("the engine does not resolve inside the checkout")
    return registry, config, bootload, store


def _declare(eng, path):
    """The engine's boot step on a registry file: the registry file read and expanded by the engine's own public reader (`registry.resolved_entries`), then
    `StoreLoader.declare()` on a fresh store. Memory only: no root is read, and the registry variable is never touched (the engine's registry guard
    allows that variable to be read by its resolver alone). Raises whatever the engine raises (the server turns any exception here into registry-error
    mode). Returns the store."""
    registry, config, bootload, store_mod = eng
    corpora = registry.resolved_entries(str(path))
    store = store_mod.LtsStore()
    bootload.StoreLoader(store, corpora, profile=config.engine_profile_config()).declare()
    return store


def judge(eng, path):
    """`("ok", {})`, `("refused", exception class name)` or `("failed", {corpus id: engine failure code})` for one registry file."""
    try:
        store = _declare(eng, path)
    except Exception as exc:  # noqa: BLE001 -- the server does the same: any exception here is a refused registry
        return "refused", type(exc).__name__
    failed = {cid: rec.get("code") for cid, rec in store.tables()[1].items()}
    return ("failed", failed) if failed else ("ok", {})


def _control(eng, tmp):
    """The planted registries must be judged as the engine judges them. Returns the control names judged otherwise."""
    missed = []
    for name, (entry, want) in CONTROLS.items():
        f = Path(tmp) / f"{name}.json"
        f.write_text(json.dumps({name: entry}), encoding="utf-8")
        got, detail = judge(eng, f)
        if got != want or (got == "failed" and set(detail) != {name}):
            missed.append(name)
    return missed


def _refusing_entries(eng, data, tmp):
    """The corpus ids whose entry, alone with the `named_roots` table, makes the engine refuse the registry."""
    out = []
    for cid, entry in data.items():
        if cid == NAMED_ROOTS_KEY:
            continue
        one = {cid: entry}
        if NAMED_ROOTS_KEY in data:
            one[NAMED_ROOTS_KEY] = data[NAMED_ROOTS_KEY]
        f = Path(tmp) / "one.json"
        f.write_text(json.dumps(one), encoding="utf-8")
        if judge(eng, f)[0] == "refused":
            out.append(cid)
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if len(argv) not in (1, 2):
        print(__doc__)
        return 2
    default = len(argv) == 1
    checkout = str(Path(__file__).resolve().parent.parent) if default else os.path.expanduser(argv[1])
    try:
        eng = _load_engine(checkout)
    except EngineUnavailable as exc:
        print("engine: cannot be imported from", "the repository holding this tool" if default else "the checkout given", f"({exc})")
        return 2
    print("engine: judged from", "the repository holding this tool" if default else "the checkout given")
    with tempfile.TemporaryDirectory(prefix="registry-check-") as tmp:
        missed = _control(eng, tmp)
        if missed:
            print("CONTROL FAILED: judged otherwise than the engine judges them:", sorted(missed))
            return 3
        print("control: all", len(CONTROLS), "planted registries judged as the engine judges them")
        try:
            data = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            print("cannot read registry:", type(exc).__name__)
            return 2
        if not isinstance(data, dict):
            print("cannot read registry: the top level is not an object")
            return 2
        entries = len([k for k in data if k != NAMED_ROOTS_KEY])
        verdict, detail = judge(eng, argv[0])
        if verdict == "ok":
            print("entries:", entries, "refused: no, failed corpora: 0")
            return 0
        if verdict == "failed":
            print("entries:", entries, "refused: no, failed corpora:", len(detail))
            for cid, code in detail.items():
                print(" ", cid, "- the engine fails this corpus:", code)
            return 1
        print("entries:", entries, "refused: YES (the engine would serve no corpus from this registry,", detail + ")")
        for cid in _refusing_entries(eng, data, tmp):
            print(" ", cid, "- the engine refuses the whole registry because of this entry")
        return 1


if __name__ == "__main__":
    sys.exit(main())
