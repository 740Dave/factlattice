"""The mutation table of the leak check's rules-set loader and text digest (scripts/leak_check.py).

Each plant is one exact text change to a COPY of the script. The suite of tests/test_leak_check.py is then run against that copy (it reads the scripts from the folder the
environment variable LEAK_CHECK_SCRIPTS_DIR names), and at least one test must turn red. A control row runs the SAME selection against an unmutated copy through the same harness
and must be green, so a harness that cannot run the tests at all never reads as "caught". A plant whose old text is not found exactly once fails here: the table cannot go stale
silently when the script is edited.

The plants numbered 1, 8 and 9 are the ones the shared workflow's requirements name (a loader that hard-codes the file list; an unknown extra file skipped instead of refusing; a
required set deleted from the overlay skipped instead of refusing). The others, and a copy of plant 9 for the sets whose required status is held by digest, are the table's own: the first line without the overlay commit, the first line without one set's name, a
required set treated as optional, and the digest with a trimmed body or with CRLF normalised.

The plants numbered 3, 4, 5, 6 and 7 are the ones the requirements name for the allowed-terms mask and its run-time lint (a builtin, or the planted control, suppressed like any other finding;
regex `\b` in place of the word rule; a lint that accepts a forbidden pin; the family pin ignored at match time; a product-name pin for a word off the closed list accepted). Beside them
are the table's own: the word printed in a lint failure, case folding, a pin pooled across words, a longer span suppressed, a dot-joined span suppressed, a match that overlaps a suppressed one
left unexamined, the closed-list check removed, a closed-list word allowed families its row does not list, a citation of any form accepted, the lint not run, the mask never applied, the lint without the
generated rules, seven ways of trusting a short leftmost match or a cut-off line, the printed-problems cap, an uncaught RecursionError, a dropped type check on a word or on a citation, and a loosened answer id.
The digest OUTPUT (the shared workflow's `pr_text_sha256`) has five plants of its own, run against the digest tests: the digest computed over a re-read title, the output written on a refusal,
the output written on a red run (and only there), the output written as soon as the pull request is read (before the scan), and a second key written beside it. The run line of the two workflow files has plants on the files themselves (WORKFLOW_PLANTS): 999999
hours, and the option missing, each run against the pin tests with the harness pointed at mutated copies of both files. Every one of them also has the unmutated control through the same harness.
The planted control of plant 3 is the run's control step (outside the mask): its failures ignored. They run tests/test_leak_check_allowed_terms.py. What this cannot show: that no OTHER mutation survives.

The runs are independent, so they go through a bounded pool (JOBS child pytest runs at once; the table's cost is the sum of 79 child runs, about 20 s each, and was the longest file of the suite). Each run gets
its OWN copy of the tree (the child's working directory, so the tests it runs read their own copy of tools/, tests/ and the workflows), its OWN copy of the scripts, its OWN TMPDIR and HOME, and its own
`--basetemp`: nothing is shared between two runs but the read-only interpreter, and the children use no port. The control rows go through the same pool and the same harness as the plants, and a harness
that cannot run the tests is proven red for a control by the last test of this file (a copy step skipped); a planted mutant must go red and a control stay green when the pool runs them side by side.
"""

import concurrent.futures
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PUBLIC_DIR = (
    ROOT / "publish" / "github" / "workflows" if (ROOT / "publish" / "github" / "workflows").is_dir() else ROOT / ".github" / "workflows"
)
REAL_SCRIPTS = PUBLIC_DIR / "scripts"
LOADER = "sixth or first_line or added_later or unexpected or missing_required or digest_held or digest_list or required_by_digest or private_word or near_spelling or listing or lone_surrogate or zero_byte or by_digest or digest_of_its_name or no_option or clean_pr or head_that_is"
DIGEST = "digest"
RUN_PIN = "run_line_of_each_workflow_file_is_pinned"  # tests/test_leak_check.py: the pin of the one run line of leak-check.yml and the shared file
ALLOWED = "allowed"  # every test of tests/test_leak_check_allowed_terms.py has `allowed` in its name

# name -> (old text, new text, the -k expression of the tests that must see it)
PLANTS = {
    "plant-1 loader hard-codes the overlay's file list": (
        "    chosen = select_sets(api, ref)\n",
        "    chosen = [r for r in select_sets(api, ref) if r in REQUIRED_SETS]\n",
        LOADER,
    ),
    "plant-8 an unknown extra file is skipped instead of refusing": (
        "    if other:\n        other = sorted",
        "    if False:\n        other = sorted",
        LOADER,
    ),
    "plant-9 a required set deleted from the overlay is skipped instead of refusing": (
        '            raise Refusal("missing", f"the overlay has no {rel}")\n    absent =',
        "            continue\n    absent =",
        LOADER,
    ),
    "plant-9 a digest-held required set deleted from the overlay is skipped instead of refusing": (
        "    if absent:\n        raise Refusal",
        "    if False:\n        raise Refusal",
        LOADER,
    ),
    "the overlay commit id is missing from the first line": (
        'LINE_OVERLAY.format(commit=files["commit"], sets=',
        'LINE_OVERLAY.format(commit="", sets=',
        LOADER,
    ),
    "a digest-held set printed by name on the first line": (
        'files["shown"][r] for r in sorted(files["rules"])',
        'r for r in sorted(files["rules"])',
        LOADER,
    ),
    "a set printed by its path in the scope line and in its refusals": (
        "(shown, shown))",
        "(rel, rel))",
        LOADER,
    ),
    "a set printed by its path": (
        '    digest = hashlib.sha256(rel.encode("utf-8", "backslashreplace")).hexdigest()\n    return (',
        '    digest = hashlib.sha256(rel.encode("utf-8", "backslashreplace")).hexdigest()\n    return rel if digest else (',
        LOADER,
    ),
    "an unexpected entry printed by its name": (
        "    return f\"unexpected entry {digest[:12]} ({kind if kind in ENTRY_TYPES else 'other'})\"",
        "    return f\"unexpected entry {name} ({kind if kind in ENTRY_TYPES else 'other'})\"",
        LOADER,
    ),
    "the listing-limit check removed": (
        "    if len(listing) >= MAX_LISTING:\n",
        "    if False:\n",
        LOADER,
    ),
    "one set's name is missing from the first line": (
        'for r in sorted(files["rules"]) + [TERMS_SET]',
        'for r in sorted(files["rules"])[1:] + [TERMS_SET]',
        LOADER,
    ),
    "a required set is treated as optional": (
        "    for rel in REQUIRED_SETS:\n",
        "    for rel in ():\n",
        LOADER,
    ),
    "the digest of a trimmed body": (
        '(body or "").encode("utf-8")',
        '(body or "").strip().encode("utf-8")',
        DIGEST,
    ),
    "the digest with CRLF normalised": (
        '(body or "").encode("utf-8")',
        '(body or "").replace("\\r\\n", "\\n").encode("utf-8")',
        DIGEST,
    ),
    "the digest output is computed over a re-read title (not the text that was scanned)": (
        "        write_digest_output(env, pr)  # only here",
        '        write_digest_output(env, {**pr, "title": api.get(f"/pulls/{number}")[1]["title"]})  # only here',
        DIGEST,
    ),
    "the digest output is written on a refusal (a fixed marker)": (
        "    except Refusal as r:\n        return refuse(r, mode)\n    except SystemExit",
        '    except Refusal as r:\n        if env.get("GITHUB_OUTPUT"):\n            open(env["GITHUB_OUTPUT"], "a").write("pr_text_sha256=refused\\n")\n        return refuse(r, mode)\n    except SystemExit',
        DIGEST,
    ),
    "the digest output is written on a red run (and only there)": (
        "    if findings:\n        report(guard, findings)",
        "    if findings:\n        write_digest_output(env, pr)\n        report(guard, findings)",
        DIGEST,
    ),
    "the digest output is written as soon as the pull request is read (before the scan)": (
        "        pr = collect_pr(api, number, event_head)\n",
        "        pr = collect_pr(api, number, event_head)\n        write_digest_output(env, pr)\n",
        DIGEST,
    ),
    "a second output key is written beside the digest": (
        '            out.write(f"{DIGEST_KEY}={digest}\\n")',
        '            out.write(f"{DIGEST_KEY}={digest}\\nextra=1\\n")',
        DIGEST,
    ),
    "plant-3 a builtin finding is suppressed like any other": (
        '        if not self.pins or rule.source == "builtin" or rule.name not in PINNABLE_FAMILIES or authored_lookaround(rule, self.context_unsafe):\n',
        "        if not self.pins or rule.name not in PINNABLE_FAMILIES or authored_lookaround(rule, self.context_unsafe):\n",
        ALLOWED,
    ),
    "plant-3 the planted control's failures are ignored (the control is suppressed)": (
        '        if failures:\n            raise Refusal("controls-failed"',
        '        if False:\n            raise Refusal("controls-failed"',
        ALLOWED,
    ),
    "plant-4 regex \\b is used in place of the word rule": (
        "    return not (start > 0 and is_word_char(text[start - 1])) and not (end < len(text) and is_word_char(text[end]))\n",
        '    return bool(re.search(r"\\b" + re.escape(text[start:end]) + r"\\b", text[max(start - 1, 0) : end + 1]))\n',
        ALLOWED,
    ),
    "plant-5 the lint accepts a forbidden pin": (
        "for f in fams if f not in PINNABLE_FAMILIES]",
        "for f in fams if False]",
        ALLOWED,
    ),
    "plant-6 the family pin is ignored at match time": (
        "fams is not None and rule.name in fams and is_whole_word",
        "fams is not None and is_whole_word",
        ALLOWED,
    ),
    "plant-7 a product-name pin for a word off the closed list is accepted": (
        '    if "product-name" in fams and (listed is None or "product-name" not in listed):',
        '    if "product-name" in fams and (listed is not None and "product-name" not in listed):',
        ALLOWED,
    ),
    "the closed-list check removed": (
        '    if "product-name" in fams and (listed is None or "product-name" not in listed):',
        "    if False:",
        ALLOWED,
    ),
    "a closed-list word is allowed families its row does not list": (
        "    if listed is not None and not set(fams) <= set(listed):",
        "    if False:",
        ALLOWED,
    ),
    "the word is printed in a lint failure": (
        'problems += [f"entry {i}: {x}" for x in found]',
        "problems += [f\"entry {i} ({e['word']}): {x}\" for x in found]",
        ALLOWED,
    ),
    "case folding in the mask": (
        "        fams = self.pins.get(word)\n",
        "        fams = next((f for w, f in self.pins.items() if w.lower() == word.lower()), None)\n",
        ALLOWED,
    ),
    "a pin is pooled across the words of the list": (
        "        fams = self.pins.get(word)\n",
        "        fams = frozenset().union(*self.pins.values()) if word in self.pins else None\n",
        ALLOWED,
    ),
    "a longer span is suppressed": (
        "        fams = self.pins.get(word)\n",
        "        fams = next((f for w, f in self.pins.items() if word.startswith(w)), None)\n",
        ALLOWED,
    ),
    "a dot-joined span is suppressed (the span cut at the dot, and no search for a longer match)": (
        "        start, end = m.span()\n        word = line[start:end]\n        fams = self.pins.get(word)\n"
        "        return fams is not None and rule.name in fams and is_whole_word(line, start, end) and not longer_match_exists(rule.rx, line, start, end, self.checks)\n",
        '        start, end = m.start(), m.start() + len(line[m.start() : m.end()].split(".")[0])\n        word = line[start:end]\n        fams = self.pins.get(word)\n'
        "        return fams is not None and rule.name in fams and is_whole_word(line, start, end)\n",
        ALLOWED,
    ),
    "a match that overlaps a suppressed one is left unexamined": (
        "        pos = m.start() + 1\n",
        "        pos = max(m.end(), m.start() + 1)\n",
        ALLOWED,
    ),
    "a longer match of the same rule is not looked for (the leftmost short match is trusted)": (
        " and not longer_match_exists(rule.rx, line, start, end, self.checks)",
        "",
        ALLOWED,
    ),
    "the longer-match search runs on a copy of the line cut at the candidate end (lookaheads cannot see past it)": (
        "    longer = (cache if cache is not None else CheckCache()).get(rx, len(text) - end)\n    if not longer:\n        return True\n    try:\n        return any(longer.match(text, p) for p in range(start, end))\n    except LONGER_ERRORS:\n        return True\n",
        "    return any(rx.fullmatch(text, p, q) for p in range(start, end) for q in range(end + 1, len(text) + 1))\n",
        ALLOWED,
    ),
    "the longer-match search stops at the end of the whitespace-delimited token": (
        "    longer = (cache if cache is not None else CheckCache()).get(rx, len(text) - end)\n    if not longer:\n        return True\n    try:\n        return any(longer.match(text, p) for p in range(start, end))\n    except LONGER_ERRORS:\n        return True\n",
        "    stop = end\n    while stop < len(text) and not text[stop].isspace():\n        stop += 1\n"
        "    return any(rx.fullmatch(text, p, q) for p in range(start, end) for q in range(end + 1, stop + 1))\n",
        ALLOWED,
    ),
    "a check that cannot be built is treated as no longer match instead of keeping the finding red": (
        "    if not longer:\n        return True\n    try:",
        "    if not longer:\n        return False\n    try:",
        ALLOWED,
    ),
    "a leading global flag is not lifted from the row's pattern": (
        "    while (m := LEADING_FLAGS.match(pat)) is not None:\n",
        "    while False:\n",
        ALLOWED,
    ),
    "a line longer than the scan limit is trusted instead of kept red": (
        "    if len(text) - start > MAX_TOKEN_SCAN:\n        return True\n",
        "",
        ALLOWED,
    ),
    "the scan limit is off by one": (
        "    if len(text) - start > MAX_TOKEN_SCAN:\n",
        "    if len(text) - start >= MAX_TOKEN_SCAN:\n",
        ALLOWED,
    ),
    "the scan limit is raised": (
        "MAX_TOKEN_SCAN = 16384\n",
        "MAX_TOKEN_SCAN = 100000\n",
        ALLOWED,
    ),
    "lookaround rows are treated as plain rows": (
        " or authored_lookaround(rule, self.context_unsafe):\n",
        ":\n",
        ALLOWED,
    ),
    "the guard's generated rules are examined for lookarounds like an author's rows": (
        "        return not isinstance(rule.ident, str) or rule.ident.lower() in context_unsafe\n",
        "        return False\n",
        ALLOWED,
    ),
    "a lookaround is looked for by searching the pattern's text": (
        "        return walk_has_lookaround(sre_parse.parse(pattern, flags), POSITIVE_LOOKAROUND_OPS if positive_only else LOOKAROUND_OPS)\n",
        '        return "(?=" in pattern or "(?!" in pattern or "(?<=" in pattern or "(?<!" in pattern\n',
        ALLOWED,
    ),
    "the walk does not descend into groups and branches": (
        "    if isinstance(node, (list, tuple)):\n        return any(walk_has_lookaround(x, ops) for x in node)\n    return False\n",
        "    return False\n",
        ALLOWED,
    ),
    "a pattern that cannot be parsed is treated as plain": (
        "        return walk_has_lookaround(sre_parse.parse(pattern, flags), POSITIVE_LOOKAROUND_OPS if positive_only else LOOKAROUND_OPS)\n    except LONGER_ERRORS:\n        return True\n",
        "        return walk_has_lookaround(sre_parse.parse(pattern, flags), POSITIVE_LOOKAROUND_OPS if positive_only else LOOKAROUND_OPS)\n    except LONGER_ERRORS:\n        return False\n",
        ALLOWED,
    ),
    "the lint does not refuse a word that hits a lookaround row": (
        "        elif authored_lookaround(r, context_unsafe):\n",
        "        elif False:\n",
        ALLOWED,
    ),
    "the per-line candidate bound is removed": (
        "            if seen > MAX_CANDIDATES_PER_LINE:\n",
        "            if False:\n",
        ALLOWED,
    ),
    "the per-line candidate bound is off by one": (
        "            if seen > MAX_CANDIDATES_PER_LINE:\n",
        "            if seen >= MAX_CANDIDATES_PER_LINE:\n",
        ALLOWED,
    ),
    "the per-line candidate bound is raised": (
        "MAX_CANDIDATES_PER_LINE = 64\n",
        "MAX_CANDIDATES_PER_LINE = 100000\n",
        ALLOWED,
    ),
    "the run's compiled-check bound is removed": (
        "            if len(self.compiled) >= MAX_COMPILED_CHECKS:\n",
        "            if False:\n",
        ALLOWED,
    ),
    "the run's compiled-check bound is off by one": (
        "            if len(self.compiled) >= MAX_COMPILED_CHECKS:\n",
        "            if len(self.compiled) > MAX_COMPILED_CHECKS:\n",
        ALLOWED,
    ),
    "the run's compiled-check bound is raised": (
        "MAX_COMPILED_CHECKS = 4096\n",
        "MAX_COMPILED_CHECKS = 10000000\n",
        ALLOWED,
    ),
    "a check the cache is too full to compile counts as no longer match instead of staying red": (
        "    if not longer:\n        return True\n    try:",
        "    if longer is None:\n        return False\n    if not longer:\n        return True\n    try:",
        ALLOWED,
    ),
    "the bound line is not printed": (
        "    if entries and (allow.checks.reached or allow.lines_over):\n",
        "    if False:\n",
        ALLOWED,
    ),
    "a generated rule with no id to look up is trusted": (
        "not isinstance(rule.ident, str) or rule.ident.lower() in context_unsafe",
        "rule.ident.lower() in context_unsafe",
        ALLOWED,
    ),
    "the contexts are not examined (no id is ever marked unsafe)": (
        "    return frozenset(k for k, frags in (contexts or {}).items() if any(pattern_has_lookaround(f, 0, True) for f in frags))\n",
        "    return frozenset()\n",
        ALLOWED,
    ),
    "a negative lookaround in a context is treated as a positive one": (
        "any(pattern_has_lookaround(f, 0, True) for f in frags))",
        "any(pattern_has_lookaround(f, 0, False) for f in frags))",
        ALLOWED,
    ),
    "only the top-level lookarounds of a pattern are examined": (
        "        return any(op in ops or walk_has_lookaround(av, ops) for op, av in node)\n",
        "        return any(op in ops for op, av in node)\n",
        ALLOWED,
    ),
    "a positive lookaround nested inside a negative one is not looked for": (
        "        return any(op in ops or walk_has_lookaround(av, ops) for op, av in node)\n",
        "        return any(op in ops or (op != sre_parse.ASSERT_NOT and walk_has_lookaround(av, ops)) for op, av in node)\n",
        ALLOWED,
    ),
    "the ids found unsafe are not handed to the mask and the lint": (
        "            mode.context_unsafe = context_unsafe_ids(contexts)\n",
        "            pass\n",
        ALLOWED,
    ),
    "the allowed-list lint runs without the generated neutrality rules": (
        "        lint_allowed_terms(guard, rules, entries, mode.context_unsafe)\n",
        "        lint_allowed_terms(guard, base, entries, mode.context_unsafe)\n",
        ALLOWED,
    ),
    "the printed-problems cap is removed": (
        '"; ".join(problems[:MAX_PRINTED_PROBLEMS]) + tail',
        '"; ".join(problems) + ""',
        ALLOWED,
    ),
    "a RecursionError in the list is not caught": (
        "    except (ValueError, RecursionError):",
        "    except ValueError:",
        ALLOWED,
    ),
    "the type check on a citation is dropped": (
        "    if not isinstance(cite, str) or not cite:",
        "    if not cite:",
        ALLOWED,
    ),
    "the type check on a word is dropped": (
        "    if not isinstance(word, str) or not word or not all(is_word_char(c) for c in word):",
        "    if not word or not all(is_word_char(c) for c in word):",
        ALLOWED,
    ),
    "the answer id's hex is loosened to one digit": (
        '    re.compile(r"DEC-DSD-[0-9A-F]{6,}-D[0-9]+"),',
        '    re.compile(r"DEC-DSD-[0-9A-F]+-D[0-9]+"),',
        ALLOWED,
    ),
    "a citation of any form is accepted": (
        "    if not any(form.fullmatch(cite) for form in CITATION_FORMS):\n        return False\n",
        "    if False:\n        return False\n",
        ALLOWED,
    ),
    "the allowed-list lint is not run": (
        "        lint_allowed_terms(guard, rules, entries, mode.context_unsafe)\n",
        "        pass\n",
        ALLOWED,
    ),
    "the mask is never applied": (
        "        allow = AllowedMask(entries, mode.context_unsafe)\n",
        "        allow = AllowedMask()\n",
        ALLOWED,
    ),
}


RUN_LINE_TEXT = "        run: python3 .github/workflows/scripts/leak_check.py --max-terms-age-hours 192\n"
# name -> (the file, old text, new text): one exact text change to a COPY of a workflow file; the pin test must turn red
WORKFLOW_PLANTS = {
    "leak-check.yml: the age limit is 999999 hours": ("leak-check.yml", RUN_LINE_TEXT, RUN_LINE_TEXT.replace("192", "999999")),
    "leak-check.yml: the age option is missing": ("leak-check.yml", RUN_LINE_TEXT, RUN_LINE_TEXT.replace(" --max-terms-age-hours 192", "")),
    "shared-leak-check.yml: the age limit is 999999 hours": ("shared-leak-check.yml", RUN_LINE_TEXT, RUN_LINE_TEXT.replace("192", "999999")),
    "shared-leak-check.yml: the age option is missing": ("shared-leak-check.yml", RUN_LINE_TEXT, RUN_LINE_TEXT.replace(" --max-terms-age-hours 192", "")),
    "shared-leak-check.yml: a second option is added": ("shared-leak-check.yml", RUN_LINE_TEXT, RUN_LINE_TEXT.replace("192", "192 --max-terms-age-hours 999999")),
}


assert not set(PLANTS) & set(WORKFLOW_PLANTS)  # one name is one run of the table


def copy_workflows(dest):
    dest.mkdir(parents=True)
    for name in ("leak-check.yml", "shared-leak-check.yml"):
        shutil.copy(PUBLIC_DIR / name, dest / name)
    return dest


# a child spends most of its wall time waiting (measured: 16% cpu), so the pool is not held below 4 on a small runner
JOBS = max(4, min(os.cpu_count() or 1, 8))
CHILD_TIMEOUT_S = 900
TREE_IGNORE = shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".venv", "*.pyc")
CONTROL_PREFIX = "control:"


def copy_scripts(dest, skip_copy=False):
    """The scripts the child's tests read, as a copy. `skip_copy` is the deliberate harness break of the last test: a folder with no scripts in it."""
    dest.mkdir(parents=True)
    for name in () if skip_copy else ("leak_check.py", "gh_api.py"):
        shutil.copy(REAL_SCRIPTS / name, dest / name)
    return dest


def run_selection(work, scripts, expr, tree, workflows=None):
    """-> (returncode, output) of the `-k expr` run of tests/test_leak_check.py and tests/test_leak_check_allowed_terms.py of the tree copy `tree` against the scripts in `scripts` (and the workflow
    files in `workflows` when given), as a child process with its own working directory (`tree`), TMPDIR, HOME and basetemp under `work`."""
    (work / "tmp").mkdir()
    (work / "home").mkdir()
    env = dict(os.environ, LEAK_CHECK_SCRIPTS_DIR=str(scripts), TMPDIR=str(work / "tmp"), HOME=str(work / "home"))
    if workflows is not None:
        env["LEAK_CHECK_WORKFLOWS_DIR"] = str(workflows)
    env.pop("PYTEST_ADDOPTS", None)
    p = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/test_leak_check.py",
            "tests/test_leak_check_allowed_terms.py",
            "-k",
            expr,
            "-q",
            "-x",
            "-p",
            "no:cacheprovider",
            f"--basetemp={work / 'child'}",
        ],
        cwd=str(tree),
        env=env,
        capture_output=True,
        text=True,
        timeout=CHILD_TIMEOUT_S,
    )
    return p.returncode, p.stdout + p.stderr


def run_one(base, index, spec, skip_copy=False):
    """One run of the table, alone in its own folder `base/<index>`: a copy of the tree, a copy of the scripts (mutated for a plant), a child pytest.
    spec is a plant's name, or CONTROL_PREFIX + the -k expression of an unmutated control. -> {"spec", "cwd", "rc", "text", "setup_error"}."""
    work = base / str(index)
    work.mkdir(parents=True)
    tree = work / "tree"
    shutil.copytree(ROOT, tree, ignore=TREE_IGNORE)
    scripts = copy_scripts(work / "scripts", skip_copy=skip_copy)
    setup_error = None
    workflows = None
    if spec.startswith(CONTROL_PREFIX):
        expr = spec[len(CONTROL_PREFIX) :]
        if expr == RUN_PIN:
            workflows = copy_workflows(work / "workflows")
    elif spec in WORKFLOW_PLANTS:
        expr = RUN_PIN
        file, old, new = WORKFLOW_PLANTS[spec]
        workflows = copy_workflows(work / "workflows")
        src = (workflows / file).read_text(encoding="utf-8")
        if src.count(old) != 1:
            setup_error = f"the plant's old text is found {src.count(old)} time(s), not once"
        else:
            (workflows / file).write_text(src.replace(old, new), encoding="utf-8")
    else:
        old, new, expr = PLANTS[spec]
        src = "" if skip_copy else (scripts / "leak_check.py").read_text(encoding="utf-8")
        if skip_copy:
            pass  # the harness break: nothing to mutate, and the child runs against an empty folder
        elif src.count(old) != 1:
            setup_error = f"the plant's old text is found {src.count(old)} time(s), not once"
        else:
            mutated = src.replace(old, new)
            compile(mutated, "leak_check.py", "exec")  # a plant that does not compile would be "caught" by a crash, not by a test
            (scripts / "leak_check.py").write_text(mutated, encoding="utf-8")
    if setup_error:
        rc, text = None, ""
    else:
        rc, text = run_selection(work, scripts, expr, tree, workflows)
    result = {"spec": spec, "cwd": str(tree), "rc": rc, "text": text, "setup_error": setup_error}
    assert work.resolve().parent == base.resolve()  # the one folder this run made, and only it, is removed
    shutil.rmtree(work)
    return result


def run_many(base, specs, jobs=JOBS, skip_copy=False):
    """Run the specs (no spec twice) in a pool of `jobs` children at once -> {spec: result}. A raise in one run is that run's result (setup_error), never the pool's."""
    assert len(set(specs)) == len(specs)

    def guarded(args):
        index, spec = args
        try:
            return run_one(base, index, spec, skip_copy)
        except Exception as e:  # noqa: BLE001 - reported as the run's own failure
            return {"spec": spec, "cwd": None, "rc": None, "text": "", "setup_error": f"{type(e).__name__}: {e}"}

    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        return {r["spec"]: r for r in pool.map(guarded, list(enumerate(specs)))}


def control_problem(r):
    """-> why a control's result is not green, or None."""
    if r["setup_error"]:
        return r["setup_error"]
    text = r["text"]
    if not (r["rc"] == 0 and re.search(r"\d+ passed", text) and "failed" not in text and "error" not in text.strip().splitlines()[-1]):
        return text[-2000:]
    return None


def plant_problem(r):
    """-> why a plant's result is not 'red by at least one test', or None; the first failing test is in r["failed"]."""
    if r["setup_error"]:
        return r["setup_error"]
    text = r["text"]
    r["failed"] = re.findall(r"^FAILED (\S+)", text, re.M)
    if not (r["rc"] == 1 and r["failed"]):
        return f"no test turned red: rc={r['rc']}\n{text[-2000:]}"
    if "error" in text.strip().splitlines()[-1]:
        return text[-500:]  # the summary line counts failures, not collection errors
    return None


@pytest.fixture(scope="module")
def table(request, tmp_path_factory):
    """The result of every run the selected tests of this module need, made in ONE pool (so a `-k` selection runs only its own rows)."""
    specs = []
    for item in request.session.items:
        if item.module is not request.module:
            continue
        if item.originalname == "test_the_unmutated_workflow_copies_are_green_through_the_same_harness_for_the_pin_tests":
            specs.append(CONTROL_PREFIX + RUN_PIN)
        elif not hasattr(item, "callspec"):
            continue
        elif item.originalname == "test_the_unmutated_control_is_green_through_the_same_harness":
            specs.append(CONTROL_PREFIX + item.callspec.params["expr"])
        elif item.originalname in ("test_each_plant_turns_at_least_one_test_red", "test_each_workflow_plant_turns_the_run_line_pin_red"):
            specs.append(item.callspec.params["plant"])

    return run_many(tmp_path_factory.mktemp("table"), sorted(set(specs)))


@pytest.mark.parametrize("expr", [LOADER, DIGEST, ALLOWED], ids=["loader", "digest", "allowed"])
def test_the_unmutated_control_is_green_through_the_same_harness(table, expr):
    assert control_problem(table[CONTROL_PREFIX + expr]) is None, control_problem(table[CONTROL_PREFIX + expr])


def test_the_unmutated_workflow_copies_are_green_through_the_same_harness_for_the_pin_tests(table):
    r = table[CONTROL_PREFIX + RUN_PIN]
    assert control_problem(r) is None, control_problem(r)
    assert re.search(r"\b2 passed", r["text"]), r["text"][-2000:]


@pytest.mark.parametrize("plant", sorted(WORKFLOW_PLANTS))
def test_each_workflow_plant_turns_the_run_line_pin_red(table, plant):
    r = table[plant]
    problem = plant_problem(r)
    assert problem is None, problem
    print(f"WORKFLOW PLANT {plant}: RED, first failing test {r['failed'][0].split('::')[-1]}")


@pytest.mark.parametrize("plant", sorted(PLANTS))
def test_each_plant_turns_at_least_one_test_red(table, plant):
    r = table[plant]
    problem = plant_problem(r)
    assert problem is None, problem
    print(f"PLANT {plant}: RED, first failing test {r['failed'][0].split('::')[-1]}")


def test_the_parallel_path_turns_a_planted_mutant_red_and_keeps_its_control_green(tmp_path):
    """Two plants and the control of their selection side by side in a pool of 3: each red, the control green, and no two runs shared a working directory."""
    plants = ["the digest of a trimmed body", "the digest with CRLF normalised"]
    got = run_many(tmp_path, plants + [CONTROL_PREFIX + DIGEST], jobs=3)
    assert control_problem(got[CONTROL_PREFIX + DIGEST]) is None, control_problem(got[CONTROL_PREFIX + DIGEST])
    for plant in plants:
        assert plant_problem(got[plant]) is None, plant_problem(got[plant])
    assert len({r["cwd"] for r in got.values()}) == 3
    assert not any(pathlib.Path(r["cwd"]).exists() for r in got.values())  # each run removed only its own folder


def test_a_harness_that_cannot_run_the_tests_reads_red_for_a_control(tmp_path):
    """The negative control of the harness: the copy step skipped (no scripts in the folder the child reads) must fail the control row. A plant run the same way is NOT asserted here on purpose: with no scripts
    it too turns tests red (measured: rc 1 and FAILED lines), which is why a plant's red is believed only beside a green control that went through the same harness."""
    got = run_many(tmp_path, [CONTROL_PREFIX + DIGEST], jobs=1, skip_copy=True)
    assert control_problem(got[CONTROL_PREFIX + DIGEST]) is not None
