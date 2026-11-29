"""The after-match mask for `allowed_terms` and the run-time allowed-list lint of the leak check (scripts/leak_check.py).

Every word, rule and term here is INVENTED (`marmotquill`, `driftquill`, `emberlatch`, `zibbleton`, `snorfle`, `tarnbolt`, `fenwick`): nothing real is read. The rules are rows of an extra rules set
of a fake overlay served by the stub HTTP server of tests/test_leak_check.py; the script runs as a subprocess, as the workflow runs it, with the caller's list in the environment variable
ALLOWED_TERMS. The unit tests call the mask and the lint directly, with real `Rule` objects of the guard.

What each group shows, and what its green cannot show:
  * the mask suppresses a finding only when its span is EXACTLY one allowed word, whole under the word rule, of a pinned family, and never for a builtin; the run's planted control is outside the mask and runs unmasked;
  * the lint refuses a pin that can never be made, a product-name pin for a word off the closed list, a finding in a family that is not pinned, a citation that is not well formed;
  * a refusal and a suppression print an index, a family and counts, never the word.
The closed list is held as digests in the script, so no test names its words; the tests that need a listed word stage a copy of the script whose table holds the digest of an invented word. The
tests/test_leak_check_mutations.py table plants a fault in a copy of the script for each rule above and runs this file against it.
"""

import ast
import hashlib
import json
import re

import pytest

from tests import test_leak_check as base_tests
from tests.test_leak_check import (
    AGENT,
    CONTEXTS_PATH,
    GUARD,
    SCRIPTS,
    TERMS_PATH,
    T,
    lc_module,
    listed,
    make_base,
    out,
    run_check,
    terms_doc,
)

server = base_tests.server  # the stub API of the first test file, as a fixture of this one

RULES_SET = "private/allowrules.tsv"
GENID, STEM, ALT, LAZY = (
    "quillmarr-architect",
    "quillmarr",
    "altquill",
    "lazyquill",
)  # a generated agent id, a second one, and two words of oddly written rows
PLINK = "plinkwort"
ANSWER = "DEC-" + "DSD-"  # built in two pieces so the file holds no record-id-shaped text
CITE = ANSWER + "1A2B3C4D5E6-D1"
REPO_CITE = "https://github.com/740Dave/examplerepo"
PLAIN, FERRY, EMBER, ZIB, SNORF, TARN, FEN, ZIP = (
    "marmotquill",
    "driftquill",
    "emberlatch",
    "zibbleton",
    "snorfle",
    "tarnbolt",
    "fenwick",
    "zipperwick",
)


def row(pattern, control, name):
    return T.join([pattern, control, "an invented rule", name]) + "\n"


ROWS = "".join(
    [
        row(PLAIN, f"a note on {PLAIN}", "agent-name"),
        row(rf"{FERRY} ferry", f"the {FERRY} ferry", "agent-name"),
        row(rf"{EMBER}(\.[a-z]+)*", f"the {EMBER} pier", "agent-name"),
        row(rf"{PLAIN}[ /._-]privateco", f"{PLAIN} privateco", "private-term"),
        row(ZIB, f"a note on {ZIB}", "client-name"),
        row(SNORF, f"a note on {SNORF}", "product-name"),
        row(rf"(?<=ref ){TARN}", f"ref {TARN}", "product-name"),
        row(TARN, f"a note on {TARN}", "agent-name"),
        row(FEN, FEN, "agent-name"),
        row(GENID, f"a note on {GENID}", "agent-name"),
        row(rf"{ALT}|{ALT}\.corp", f"an {ALT} note", "agent-name"),
        row(rf"{PLINK}|{PLINK}\.corp(?=\.)", f"a {PLINK} note", "agent-name"),
        row(rf"{LAZY}(?:\.corp)??", f"a {LAZY} note", "agent-name"),
        row(ZIP, f"a note on {ZIP}", "api-secret"),
    ]
)


def entry(word, fams=("agent-name",), cite=CITE):
    return {"word": word, "families": list(fams), "citation": cite}


def allowed(*entries):
    return {"ALLOWED_TERMS": json.dumps(list(entries))}


def with_rules(server):
    server.overlay[RULES_SET] = ROWS.encode()


def staged_base(tmp_path, pins=None, constants=None):
    """A base checkout whose copy of the script holds the closed list `pins` ({word: families}, held as digests) in place of the shipped one."""
    base = make_base(tmp_path)
    if pins is not None:
        path = base / ".github" / "workflows" / "scripts" / "leak_check.py"
        table = {hashlib.sha256(w.encode()).hexdigest(): tuple(f) for w, f in pins.items()}
        text, n = re.subn(
            r"^PRODUCT_NAME_PINS = .*$", lambda _m: f"PRODUCT_NAME_PINS = {table!r}", path.read_text(encoding="utf-8"), count=1, flags=re.M
        )
        assert n == 1, "the script has no one-line PRODUCT_NAME_PINS assignment"
        path.write_text(text, encoding="utf-8")
    for name, value in (constants or {}).items():
        path = base / ".github" / "workflows" / "scripts" / "leak_check.py"
        text, n = re.subn(rf"^{name} = .*$", f"{name} = {value!r}", path.read_text(encoding="utf-8"), count=1, flags=re.M)
        assert n == 1, f"the script has no one-line {name} assignment"
        path.write_text(text, encoding="utf-8")
    return base


def run_with(tmp_path, server, entries, body=None, title=None, pins=None, files=None, raw=None, constants=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    with_rules(server)
    if body is not None:
        server.pr["body"] = body
    if title is not None:
        server.pr["title"] = title
    if files is not None:
        server.pr["files"] = files
    env = {"ALLOWED_TERMS": raw} if raw is not None else allowed(*entries)
    return run_check(tmp_path, server, extra_env=env, base=staged_base(tmp_path, pins, constants))


def per_rule(p):
    m = re.search(r"Per rule: (\{.*?\})\.", p.stdout)
    return ast.literal_eval(m.group(1)) if m else None


def words_absent(p, *words):
    for w in words:
        assert w not in out(p), f"a word is printed: {w!r}"


# ---------------------------------------------------------------------------------------------------------------------------------- the mask, end to end
def test_allowed_word_alone_is_green_and_the_same_pr_without_the_list_is_red(tmp_path, server):
    p = run_with(tmp_path, server, [entry(PLAIN)], body=f"ask {PLAIN} about it.", title=f"{PLAIN} notes")
    assert p.returncode == 0 and any(x.startswith("RESULT: green") for x in p.stdout.splitlines()), out(p)
    assert "leak-check allowed-terms: entries=1 suppressed=2 per family: {'agent-name': 2}; the words are not printed" in listed(p), out(p)
    words_absent(p, PLAIN)
    red = run_with(tmp_path / "again", server, [], body=f"ask {PLAIN} about it.", title=f"{PLAIN} notes")  # the same text, nothing allowed
    assert red.returncode == 1 and per_rule(red) == {"agent-name": 2}, out(red)


@pytest.mark.parametrize("raw", [None, "[]"], ids=["absent", "empty-list"])
def test_allowed_absent_or_empty_suppresses_nothing_and_prints_no_allowed_line(tmp_path, server, raw):
    with_rules(server)
    server.pr["body"] = f"ask {PLAIN}"
    p = run_check(tmp_path, server, extra_env=None if raw is None else {"ALLOWED_TERMS": raw})
    assert p.returncode == 1 and per_rule(p) == {"agent-name": 1}, out(p)
    assert "leak-check allowed-terms" not in out(p)


def test_allowed_listed_word_of_the_closed_list_passes_only_with_its_pin_and_citation(tmp_path, server):
    pins = {SNORF: ("product-name",)}
    ok = run_with(tmp_path / "a", server, [entry(SNORF, ("product-name",), REPO_CITE)], body=f"use {SNORF} here", pins=pins)
    assert ok.returncode == 0 and "suppressed=1 per family: {'product-name': 1}" in out(ok), out(ok)
    no_pin = run_with(tmp_path / "b", server, [entry(SNORF, ("agent-name",), REPO_CITE)], body=f"use {SNORF} here", pins=pins)
    assert no_pin.returncode == 1 and "entry 0: a finding of family product-name is not pinned for it" in out(no_pin), out(no_pin)
    bad_cite = run_with(tmp_path / "c", server, [entry(SNORF, ("product-name",), "https://example.test/x")], body="clean", pins=pins)
    assert bad_cite.returncode == 1 and "entry 0: has a citation that is not well formed" in out(bad_cite), out(bad_cite)
    words_absent(ok, SNORF)
    words_absent(no_pin, SNORF)
    words_absent(bad_cite, SNORF)


def test_allowed_listed_word_that_also_hits_the_client_family_is_refused(tmp_path, server):
    server.overlay["private/allowclient.tsv"] = row(SNORF, f"a note on {SNORF} again", "client-name").encode()
    p = run_with(tmp_path, server, [entry(SNORF, ("product-name",), REPO_CITE)], body="clean", pins={SNORF: ("product-name",)})
    assert p.returncode == 1 and "entry 0: a finding of family client-name is not pinned for it" in out(p), out(p)
    words_absent(p, SNORF)


def test_allowed_client_word_stays_red_under_a_list_that_allows_other_words(tmp_path, server):
    p = run_with(tmp_path, server, [entry(PLAIN)], body=f"{ZIB} and {PLAIN}")
    assert p.returncode == 1 and per_rule(p) == {"client-name": 1}, out(p)
    words_absent(p, ZIB, PLAIN)


JOINS = {"hyphen": "-", "underscore": "_", "slash": "/", "space": " ", "dot": "."}


@pytest.mark.parametrize("how", sorted(JOINS))
def test_allowed_longer_private_term_joined_by_each_character_stays_red(tmp_path, server, how):
    p = run_with(tmp_path, server, [entry(PLAIN)], body=f"see {PLAIN}{JOINS[how]}privateco today")
    assert p.returncode == 1 and per_rule(p) == {"private-term": 1} | ({"agent-name": 1} if how in ("hyphen", "underscore") else {}), out(p)
    words_absent(p, PLAIN, "privateco")


@pytest.mark.parametrize(
    "text",
    [f"{PLAIN}-deploy", f"{PLAIN}_deploy", f"x_{PLAIN}", f"{PLAIN}ery", f"a-{PLAIN}"],
    ids=["hyphen-after", "underscore-after", "underscore-before", "letters-after", "hyphen-before"],
)
def test_allowed_word_inside_a_longer_token_stays_red(tmp_path, server, text):
    p = run_with(tmp_path, server, [entry(PLAIN)], body=f"see {text} today")
    assert p.returncode == 1 and per_rule(p) == {"agent-name": 1}, out(p)
    words_absent(p, PLAIN)


def test_allowed_dot_joined_span_stays_red_and_a_closing_full_stop_does_not(tmp_path, server):
    red = run_with(tmp_path / "a", server, [entry(EMBER)], body=f"the host {EMBER}.internal.example is private")
    assert red.returncode == 1 and per_rule(red) == {"agent-name": 1}, out(red)
    green = run_with(tmp_path / "b", server, [entry(EMBER)], body=f"we met at {EMBER}. It was fine.")
    assert green.returncode == 0 and "suppressed=1" in out(green), out(green)
    words_absent(red, EMBER)


def test_allowed_multiword_private_term_containing_the_word_stays_red(tmp_path, server):
    p = run_with(tmp_path, server, [entry(FERRY)], body=f"the {FERRY} ferry docks at noon")
    assert p.returncode == 1 and per_rule(p) == {"agent-name": 1}, out(p)
    words_absent(p, FERRY)


def test_allowed_lowercase_stays_red_when_only_the_capitalised_spelling_is_listed(tmp_path, server):
    spelling = PLAIN.capitalize()
    p = run_with(tmp_path / "a", server, [entry(spelling)], body=f"ask {PLAIN} about it")
    assert p.returncode == 1 and per_rule(p) == {"agent-name": 1}, out(p)
    g = run_with(tmp_path / "b", server, [entry(spelling)], body=f"ask {spelling} about it")
    assert g.returncode == 0, out(g)
    words_absent(p, PLAIN, spelling)


def test_allowed_builtin_finding_that_contains_the_word_stays_red(tmp_path, server):
    path_text = (
        'ROOT = "/Us' + f'ers/{PLAIN}/checkout"\n'
    )  # an absolute path holding the allowed word (split so this file holds no such path)
    p = run_with(tmp_path, server, [entry(PLAIN)], files={"c.py": path_text})
    assert p.returncode == 1 and per_rule(p) == {"absolute-home-path": 1}, out(
        p
    )  # the word's own finding is suppressed, the builtin's is not
    assert "suppressed=1" in out(p)
    words_absent(p, PLAIN)


def test_allowed_rule_pinned_for_one_family_does_not_suppress_another_family_on_the_same_span(tmp_path, server):
    p = run_with(
        tmp_path, server, [entry(TARN)], body=f"see ref {TARN} now"
    )  # the bare word hits agent-name only; here a second family hits the same span
    assert p.returncode == 1 and per_rule(p) == {"product-name": 1}, out(p)
    assert "suppressed=1 per family: {'agent-name': 1}" in out(p)
    words_absent(p, TARN)


def test_allowed_controls_still_run_under_a_list_and_a_mute_matcher_is_refused(tmp_path, server):
    with_rules(server)
    base = staged_base(tmp_path)
    g = base / "tools" / "disclosure_guard.py"
    text = g.read_text(encoding="utf-8")
    muted = text.replace("return [r for r in rules if r.rx.search(line)]", "return []")
    assert muted != text
    g.write_text(muted, encoding="utf-8")
    p = run_check(tmp_path, server, extra_env=allowed(entry(PLAIN)), base=base)
    assert p.returncode == 1 and "(controls-failed)" in p.stdout, out(p)


# ---------------------------------------------------------------------------------------------------------------------------------- the run-time lint, end to end
LINT_CASES = {
    "a word of the client family, pinned for it": (entry(ZIB, ("client-name",)), "pins client-name, which can never be pinned"),
    "a word of the client family, not pinned": (entry(ZIB, ("agent-name",)), "a finding of family client-name is not pinned for it"),
    "a word of a secret rule, pinned for it": (entry(ZIP, ("api-secret",)), "pins an unrecognised family, which can never be pinned"),
    "a word of a secret rule, not pinned": (entry(ZIP, ("agent-name",)), "a finding of family api-secret is not pinned for it"),
    "a product-name word with no pin": (entry(SNORF, ("agent-name",)), "a finding of family product-name is not pinned for it"),
    "a product-name pin for a word off the closed list": (
        entry(SNORF, ("product-name",), REPO_CITE),
        "pins product-name, and its word is not on the closed list",
    ),
    "a citation that is not well formed": (entry(PLAIN, ("agent-name",), "see the thread"), "has a citation that is not well formed"),
    "a citation with a dot-dot path": (
        entry(PLAIN, ("agent-name",), "https://github.com/740Dave/r/blob/" + "a" * 40 + "/a/../x"),
        "has a citation that is not well formed",
    ),
}


@pytest.mark.parametrize("what", sorted(LINT_CASES))
def test_allowed_lint_refuses_naming_the_entry_index_and_the_family_and_never_the_word(tmp_path, server, what):
    bad, phrase = LINT_CASES[what]
    p = run_with(tmp_path, server, [entry("quietword"), entry(EMBER), bad], body="clean")  # the bad entry is at index 2
    assert p.returncode == 1 and "(allowed-terms-lint)" in p.stdout, out(p)
    assert f"entry 2: {phrase}" in out(p), out(p)
    assert "entry 0:" not in out(p) and "entry 1:" not in out(p)
    assert not any("/pulls/" in c[1] for c in server.calls)  # refused before the PR is read
    words_absent(p, bad["word"])


def test_allowed_lint_passes_an_unchanged_list_of_pinned_words_and_a_word_no_rule_fires_on(tmp_path, server):
    p = run_with(tmp_path, server, [entry(PLAIN), entry(EMBER), entry("quietword", ("agent-name",), REPO_CITE)], body="clean")
    assert p.returncode == 0, out(p)


SHAPES = {
    "not JSON": "{not json",
    "not a list": '{"word": "x"}',
    "an entry that is not an object": '["x"]',
    "an entry without a citation": json.dumps([{"word": "x", "families": ["agent-name"]}]),
    "an entry with no families": json.dumps([entry("x", ())]),
    "an entry with an extra key": json.dumps([entry("x") | {"note": "y"}]),
    "a word with a dot": json.dumps([entry("x.y")]),
    "a word with a space": json.dumps([entry("x y")]),
    "an empty word": json.dumps([entry("")]),
    "a family twice": json.dumps([entry("x", ("agent-name", "agent-name"))]),
    "a repeated key": '[{"word": "x", "word": "y", "families": ["agent-name"], "citation": "' + CITE + '"}]',
    "an empty value": "",
    "a nesting deeper than the parser allows": "[" * 100000,
    "a word that is a number": json.dumps([{"word": 5, "families": ["agent-name"], "citation": CITE}]),
    "a citation that is a number": json.dumps([{"word": "x", "families": ["agent-name"], "citation": 5}]),
    "families that are not a list": json.dumps([{"word": "x", "families": "agent-name", "citation": CITE}]),
    "more than the most entries": json.dumps([entry(f"w{i}") for i in range(201)]),
}


@pytest.mark.parametrize("what", sorted(SHAPES))
def test_allowed_list_of_the_wrong_shape_fails_the_run_closed_before_anything_is_read(tmp_path, server, what):
    p = run_with(tmp_path, server, [], body="clean", raw=SHAPES[what])
    assert p.returncode == 1 and p.stdout.splitlines()[0] == "neutrality terms: REQUIRED, REFUSED (allowed-terms)", out(p)
    assert not any("/contents/" in c[1] or "/pulls/" in c[1] for c in server.calls)
    assert "ALLOWED_TERMS" in out(p)


def test_allowed_list_that_overflows_the_parser_stack_is_refused_whatever_the_platform_stack_depth(monkeypatch):
    """The deep-nesting row above only reaches the parser's recursion limit on some platforms; here the parse itself raises RecursionError, so the refusal is proven on every one."""
    lc = lc_module()

    def overflow(*args, **kwargs):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(lc.json, "loads", overflow)
    with pytest.raises(lc.Refusal) as e:
        lc.parse_allowed_terms({"ALLOWED_TERMS": "[]"})
    assert "ALLOWED_TERMS is not valid JSON (the value is not printed)" in str(e.value)


def test_allowed_shape_refusal_names_the_entry_index_and_never_its_word(tmp_path, server):
    p = run_with(
        tmp_path, server, [], body="clean", raw=json.dumps([entry("fine"), {"word": "secretish", "families": [], "citation": CITE}])
    )
    assert p.returncode == 1 and "entry 1 (counting from 0)" in out(p), out(p)
    words_absent(p, "secretish")


# ---------------------------------------------------------------------------------------------------------------------------------- the closed list
def test_allowed_closed_list_is_five_hashes_of_pinnable_families_and_names_no_word():
    mod = lc_module()
    table = mod.PRODUCT_NAME_PINS
    assert len(table) == 5 and all(re.fullmatch(r"[0-9a-f]{64}", k) for k in table)
    assert all("product-name" in fams and set(fams) <= mod.PINNABLE_FAMILIES for fams in table.values())
    assert sorted(len(f) for f in table.values()) == [1, 1, 1, 1, 3]
    text = (SCRIPTS / "leak_check.py").read_text(encoding="utf-8")
    for token in set(re.findall(r"[A-Za-z0-9_]+", text)) | set(re.findall(r"[A-Za-z0-9_-]+", text)):
        assert hashlib.sha256(token.encode()).hexdigest() not in table, "a word of the closed list is in the script's plain text"


def test_allowed_pinnable_families_never_include_the_client_family_or_a_builtin_name():
    mod = lc_module()
    guard = mod.load_guard(GUARD.parents[1])
    assert "client-name" not in mod.PINNABLE_FAMILIES
    assert not ({r.name for r in guard.BUILTIN_RULES} & mod.PINNABLE_FAMILIES)


# ---------------------------------------------------------------------------------------------------------------------------------- the mask and the lint, called directly
@pytest.fixture(scope="module")
def lc():
    return lc_module()


@pytest.fixture(scope="module")
def guard(lc):
    return lc.load_guard(GUARD.parents[1])


def rule(guard, pattern, name="agent-name", source="overlay.tsv:1", control=None):
    return guard.Rule(name, pattern, control or f"x {pattern} x", "an invented rule", source)


def masks(lc, guard, line, word=PLAIN, fams=("agent-name",), pattern=PLAIN, **kw):
    mask = lc.AllowedMask([entry(word, fams)])
    return mask.suppresses(rule(guard, pattern, **kw), line)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"ask {PLAIN} now", True),
        (f"{PLAIN}", True),
        (f"({PLAIN})", True),
        (f"{PLAIN}.", True),
        (f"{PLAIN}/x", True),
        (f"a {PLAIN} b {PLAIN}", True),
        (f"{PLAIN}-x", False),
        (f"x-{PLAIN}", False),
        (f"{PLAIN}_x", False),
        (f"x_{PLAIN}", False),
        (f"{PLAIN}7", False),
        (f"{PLAIN}é", False),
        (f"{PLAIN}́", False),
        (f"a {PLAIN} b {PLAIN}x", False),
        ("nothing here", False),
    ],
)
def test_allowed_mask_word_rule(lc, guard, line, expected):
    assert masks(lc, guard, line) is expected


def test_allowed_mask_never_suppresses_a_builtin_even_when_its_name_and_span_fit(lc, guard):
    assert masks(lc, guard, f"ask {PLAIN}", source="builtin") is False
    assert masks(lc, guard, f"ask {PLAIN}", source="overlay.tsv:1") is True  # the control: the same rule from an overlay row is suppressed


def test_allowed_mask_treats_a_span_that_is_the_rules_own_control_like_any_other(lc, guard):
    """A generated rule's control IS its id, so a control equal to the word must not make the word impossible to allow."""
    assert masks(lc, guard, f"ask {PLAIN}", control=PLAIN) is True
    assert masks(lc, guard, f"ask {PLAIN}", control=f"a {PLAIN}") is True


def test_allowed_mask_ignores_a_family_the_word_is_not_pinned_for(lc, guard):
    assert masks(lc, guard, f"ask {PLAIN}", fams=("neutrality-agent-id",)) is False
    assert masks(lc, guard, f"ask {PLAIN}", fams=("agent-name", "neutrality-agent-id")) is True


def test_allowed_mask_pins_are_per_word_not_pooled(lc, guard):
    mask = lc.AllowedMask([entry(PLAIN, ("agent-name",)), entry(EMBER, ("corpus-id",))])
    assert mask.suppresses(rule(guard, EMBER), f"the {EMBER}") is False  # EMBER is pinned for corpus-id only
    assert mask.suppresses(rule(guard, EMBER, name="corpus-id"), f"the {EMBER}") is True
    assert mask.suppresses(rule(guard, PLAIN, name="corpus-id"), f"the {PLAIN}") is False


def test_allowed_mask_is_case_sensitive(lc, guard):
    assert masks(lc, guard, f"ask {PLAIN.capitalize()}", word=PLAIN) is False
    assert masks(lc, guard, f"ask {PLAIN}", word=PLAIN.capitalize()) is False
    assert masks(lc, guard, f"ask {PLAIN.capitalize()}", word=PLAIN.capitalize()) is True


def test_allowed_mask_does_not_suppress_a_longer_span_or_a_dot_joined_span(lc, guard):
    assert masks(lc, guard, f"the {PLAIN} ferry", pattern=rf"{PLAIN} ferry") is False
    assert masks(lc, guard, f"the {PLAIN}.internal host", pattern=rf"{PLAIN}(\.[a-z]+)*") is False
    assert masks(lc, guard, f"the {PLAIN}.", pattern=rf"{PLAIN}(\.[a-z]+)*") is True


def test_allowed_mask_looks_at_matches_that_overlap_a_suppressed_one(lc, guard):
    assert masks(lc, guard, f"{PLAIN} x", pattern=rf"{PLAIN}|{PLAIN[3:]} x") is False


def test_allowed_mask_suppresses_nothing_for_a_rule_family_it_cannot_tell_or_that_is_not_pinnable(lc, guard):
    assert masks(lc, guard, f"ask {PLAIN}", name="rule-7", fams=("rule-7",)) is False
    assert masks(lc, guard, f"ask {PLAIN}", name="client-name", fams=("client-name",)) is False


def test_allowed_mask_with_no_entries_suppresses_nothing_and_counts_nothing(lc, guard):
    mask = lc.AllowedMask()
    assert mask.suppresses(rule(guard, PLAIN), f"ask {PLAIN}") is False and mask.counts == {}


def lint(lc, guard, rules, *entries):
    lc.lint_allowed_terms(guard, rules, list(entries))


def test_allowed_lint_refuses_a_builtin_that_fires_on_the_word_whatever_is_pinned(lc, guard):
    builtin = rule(guard, PLAIN, name="absolute-home-path", source="builtin")
    with pytest.raises(lc.Refusal) as e:
        lint(lc, guard, [builtin], entry(PLAIN, ("agent-name", "absolute-home-path")))
    msg = str(e.value)
    assert (
        "entry 0: a builtin rule (absolute-home-path) fires on it" in msg
        and "entry 0: pins absolute-home-path, which can never be pinned" in msg
    )
    assert PLAIN not in msg


def test_allowed_lint_refuses_a_pin_for_each_family_that_can_never_be_pinned(lc, guard):
    for fam in ("client-name", "absolute-home-path", "mac-address", "api-secret", "rule-3"):
        with pytest.raises(lc.Refusal) as e:
            lint(lc, guard, [], entry(PLAIN, (fam,)))
        assert "entry 0: pins " in str(e.value) and PLAIN not in str(e.value)
    lint(
        lc, guard, [], entry(PLAIN, ("agent-name", "neutrality-agent-id", "neutrality-corpus-id", "corpus-id"))
    )  # the control: the pinnable ones pass


def test_allowed_lint_holds_a_closed_list_word_to_the_families_its_row_allows(lc, guard, monkeypatch):
    monkeypatch.setattr(lc, "PRODUCT_NAME_PINS", {hashlib.sha256(SNORF.encode()).hexdigest(): ("product-name",)})
    lint(lc, guard, [], entry(SNORF, ("product-name",), REPO_CITE))  # the control: the listed pin passes
    with pytest.raises(lc.Refusal) as e:
        lint(lc, guard, [], entry(SNORF, ("product-name", "agent-name"), REPO_CITE))
    assert "entry 0: pins a family the closed list does not allow for its word" in str(e.value) and SNORF not in str(e.value)
    with pytest.raises(lc.Refusal) as e:
        lint(lc, guard, [], entry("othername", ("product-name",), REPO_CITE))
    assert "entry 0: pins product-name, and its word is not on the closed list" in str(e.value)


@pytest.mark.parametrize(
    "cite",
    [REPO_CITE, "https://github.com/740Dave/r/blob/" + "0" * 40 + "/docs/a_b.md", ANSWER + "ABCDEF01234-D2"],
    ids=["repository", "file-at-sha", "answer-id"],
)
def test_allowed_citation_forms_that_pass(lc, cite):
    assert lc.citation_ok(cite)


@pytest.mark.parametrize(
    "cite",
    [
        "",
        "https://github.com/other/r",
        REPO_CITE + "/",
        REPO_CITE + "/tree/main",
        "https://github.com/740Dave/r/blob/main/x.md",
        "https://github.com/740Dave/r/blob/" + "0" * 39 + "/x",
        "DEC-DSD-xyz",
        ANSWER + "ABCDEF01234",
        "DEC-DSD-1-D1",
        "DEC-DSD-12345-D1",
        REPO_CITE + " ",
    ],
)
def test_allowed_citation_forms_that_fail(lc, cite):
    assert not lc.citation_ok(cite)


def test_allowed_lint_caps_what_it_prints_at_twenty_problems_and_counts_the_rest(lc, guard):
    with pytest.raises(lc.Refusal) as e:
        lint(lc, guard, [], *[entry(f"w{i}", ("client-name",)) for i in range(30)])
    msg = str(e.value)
    assert len(re.findall(r"entry \d+:", msg)) == 20 and msg.endswith(" and 10 more") and "30 problem(s)" in msg


def test_allowed_citation_answer_id_needs_six_hex_digits_at_least(lc):
    assert lc.citation_ok("DEC-DSD-123456-D1") and not lc.citation_ok("DEC-DSD-12345-D1")


# ---------------------------------------------------------------------------------------------------------------------------------- generated ids, the planted control, the leftmost span
def with_ids(server, *ids):
    server.overlay[TERMS_PATH] = json.dumps(terms_doc(agents=[AGENT, *ids])).encode()


def test_allowed_generated_id_pinned_for_both_families_passes_the_lint_and_is_suppressed_while_the_planted_control_stays_red(
    tmp_path, server
):
    with_ids(server, GENID)
    both = ("agent-name", "neutrality-agent-id")
    p = run_with(tmp_path / "a", server, [entry(GENID, both)], body=f"ask {GENID}.")
    assert p.returncode == 0, out(p)
    assert "suppressed=2 per family: {'agent-name': 1, 'neutrality-agent-id': 1}" in out(p), out(p)
    words_absent(p, GENID)
    # the same run's planted control (every rule fires on its own control; the generated rule's control IS the id) is outside the mask: a mute matcher is still refused
    base = staged_base(tmp_path / "b")
    g = base / "tools" / "disclosure_guard.py"
    text = g.read_text(encoding="utf-8")
    muted = text.replace("return [r for r in rules if r.rx.search(line)]", "return []")
    assert muted != text
    g.write_text(muted, encoding="utf-8")
    red = run_check(tmp_path / "b", server, extra_env=allowed(entry(GENID, both)), base=base)
    assert red.returncode == 1 and "(controls-failed)" in red.stdout, out(red)


def test_allowed_capitalised_word_is_green_against_a_lower_case_generated_id_and_the_lower_case_stays_red(tmp_path, server):
    with_ids(server, STEM)
    cap = STEM.capitalize()
    g = run_with(tmp_path / "a", server, [entry(cap, ("neutrality-agent-id",))], body=f"ask {cap} now")
    assert g.returncode == 0 and "suppressed=1 per family: {'neutrality-agent-id': 1}" in out(g), out(g)
    r = run_with(tmp_path / "b", server, [entry(cap, ("neutrality-agent-id",))], body=f"ask {STEM} now")
    assert r.returncode == 1 and per_rule(r) == {"neutrality-agent-id": 1}, out(r)
    words_absent(r, STEM, cap)


def test_allowed_lint_runs_over_the_generated_neutrality_rules(tmp_path, server):
    with_ids(server, STEM)
    p = run_with(tmp_path, server, [entry(STEM, ("agent-name",))], body="clean")
    assert p.returncode == 1 and "entry 0: a finding of family neutrality-agent-id is not pinned for it" in out(p), out(p)
    words_absent(p, STEM)


@pytest.mark.parametrize("word", [ALT, LAZY])
def test_allowed_word_of_a_row_that_picks_a_short_leftmost_match_stays_red_when_a_longer_private_term_follows(tmp_path, server, word):
    red = run_with(tmp_path / "a", server, [entry(word)], body=f"see {word}.corp today")
    assert red.returncode == 1 and per_rule(red) == {"agent-name": 1}, out(red)
    green = run_with(tmp_path / "b", server, [entry(word)], body=f"see {word} today and {word}.")
    assert green.returncode == 0, out(green)
    words_absent(red, word)


@pytest.mark.parametrize(
    ("pattern", "line", "expected"),
    [
        (rf"{PLAIN}|{PLAIN}\.corp", f"see {PLAIN}.corp", False),
        (rf"{PLAIN}(?:\.corp)??", f"see {PLAIN}.corp", False),
        (rf"{PLAIN}|{PLAIN}\.corp", f"see {PLAIN}.corp.", False),
        (rf"{PLAIN}|{PLAIN}\.corp", f"see {PLAIN}. corp", True),
        (rf"{PLAIN}|{PLAIN}\.corp", f"see {PLAIN} .corp", True),
        (rf"{PLAIN}|{PLAIN}\.corp", f"see {PLAIN}", True),
    ],
)
def test_allowed_mask_looks_for_a_longer_match_of_the_same_rule_to_the_end_of_the_token(lc, guard, pattern, line, expected):
    assert masks(lc, guard, line, pattern=pattern) is expected


def test_allowed_mask_fails_closed_when_the_token_after_the_word_is_longer_than_the_scan_limit(lc, guard):
    assert masks(lc, guard, f"{PLAIN}." + "." * lc.MAX_TOKEN_SCAN) is False
    assert masks(lc, guard, f"{PLAIN}. " + "." * lc.MAX_TOKEN_SCAN) is False  # the scan runs to the end of the LINE, not the token


def test_allowed_word_is_masked_in_a_file_path_and_in_the_branch_name_too(tmp_path, server):
    server.pr["branch"] = f"feature/{PLAIN}"
    p = run_with(tmp_path, server, [entry(PLAIN)], files={f"docs/{PLAIN}/notes.txt": "x = 1\n"})
    assert p.returncode == 0 and "suppressed=2 per family: {'agent-name': 2}" in out(p), out(p)
    words_absent(p, PLAIN)


# ---------------------------------------------------------------------------------------------------------------------------------- the longer-match check is exact: the full line, to its end, capped
QM = "Quillmarr"
B_ROWS = [
    ("B1 alternation short-first, dot", r"quillmarr|quillmarr\.corp", "x Quillmarr.corp y", False),
    ("B2 alternation long-first, dot", r"quillmarr\.corp|quillmarr", "x Quillmarr.corp y", False),
    ("B3 lazy optional, dot", r"quillmarr(?:\.corp)??", "x Quillmarr.corp y", False),
    ("B4 lazy star, slash", r"quillmarr(?:/\w+)*?", "x Quillmarr/zqvault y", False),
    ("B5 possessive greedy", r"quillmarr(?:\.corp)?+", "x Quillmarr.corp y", False),
    ("B7 start before the span, covers it", r"zq\.quillmarr|quillmarr", "x zq.Quillmarr y", False),
    ("B8 start inside the span, ends past", r"quillmarr|marr\.corp", "x Quillmarr.corp y", False),
    ("B11 the longer alternative carries a lookahead", r"quillmarr|quillmarr\.corp(?=\.)", "x Quillmarr.corp.net y", False),
    ("B12 the longer alternative ends with a non-boundary", r"quillmarr|quillmarr\.cor\B", "x Quillmarr.corp y", False),
    ("B13 several words, short alternative first", r"quillmarr|quillmarr zqvault", "x Quillmarr zqvault y", False),
    ("B14 a no-break space joins them", r"quillmarr|quillmarr\szqvault", "x Quillmarr\u00a0zqvault y", False),
    ("B15 a zero-width joiner joins them", "quillmarr|quillmarr\u200dzqvault", "x Quillmarr\u200dzqvault y", False),
    ("B16 a soft hyphen joins them", "quillmarr|quillmarr\u00adzqvault", "x Quillmarr\u00adzqvault y", False),
    ("B17 a zero-width space joins them", "quillmarr|quillmarr\u200bzqvault", "x Quillmarr\u200bzqvault y", False),
    ("B18 a plain row, the word alone", r"quillmarr", "x Quillmarr y", True),
    ("B19 a plain row, the word then a dot", r"quillmarr", "x Quillmarr.corp y", True),
    ("B20 a lookahead in the authored row: never suppressed", r"quillmarr(?=\.corp)", "x Quillmarr.corp y", False),
    ("B21 a lookbehind in the authored row: never suppressed", r"(?<=zq\.)quillmarr", "x zq.Quillmarr y", False),
    ("B22 a leading global flag is lifted", r"(?i)quillmarr(?:\.corp)??", "x Quillmarr.corp y", False),
    ("B23 a verbose row, short alternative first", r"(?x) quillmarr | quillmarr \. corp", "x Quillmarr.corp y", False),
    ("B24 a row the check cannot compile stays red (a verbose trailing comment)", "(?x)quillmarr # a note", "x Quillmarr y", False),
    ("B26 a leading global flag is lifted and the word alone is suppressed", r"(?i)quillmarr", "x Quillmarr y", True),
    ("B27 the word ends the line", r"quillmarr", "x Quillmarr", True),
    ("B28 a shorter match of the same row inside the word", r"quillmarr|marr", "x Quillmarr y", False),
    (
        "B25 the longer match is on a later part of a long line",
        r"quillmarr|quillmarr\.corp(?=\.)",
        "a b c " * 5 + "x Quillmarr.corp.net",
        False,
    ),
]


@pytest.mark.parametrize(("name", "pattern", "line", "expected"), B_ROWS, ids=[r[0].split()[0] for r in B_ROWS])
def test_allowed_mask_longer_match_is_checked_on_the_full_line(lc, guard, name, pattern, line, expected):
    assert masks(lc, guard, line, word=QM, pattern=pattern) is expected, name


def test_allowed_word_that_hits_a_lookaround_row_is_refused_by_the_lint_naming_the_index_and_family(tmp_path, server):
    cap = PLINK.capitalize()
    p = run_with(tmp_path, server, [entry("quietword"), entry(cap)], body="clean")
    assert p.returncode == 1 and "(allowed-terms-lint)" in p.stdout, out(p)
    assert "entry 1: a finding of a row of family agent-name that holds a lookaround is never suppressed" in out(p), out(p)
    assert "entry 0:" not in out(p)
    assert not any("/pulls/" in c[1] for c in server.calls)
    words_absent(p, PLINK)


@pytest.mark.parametrize(
    ("pattern", "line"),
    [(r"quillmarr|quillmarr\.corp(?=\.)", "x Quillmarr.corp.net y"), (r"quillmarr|quillmarr\.cor\B", "x Quillmarr.corp y")],
)
def test_allowed_longer_match_check_sees_a_lookahead_on_the_long_form(lc, guard, pattern, line):
    """The check itself is exact whatever the row holds (the mask refuses lookaround rows before it, but the check does not rely on that)."""
    rx = guard.Rule("agent-name", pattern, "", "x", "overlay.tsv:1").rx
    m = next(lc.iter_matches(rx, line))
    assert lc.longer_match_exists(rx, line, m.start(), m.end()) is True


def test_allowed_scan_limit_is_16384_characters_from_the_start_of_the_finding(lc, guard):
    assert lc.MAX_TOKEN_SCAN == 16384
    for n, expected in ((16383, True), (16384, True), (16385, False)):
        line = PLAIN + " " + "a" * (n - len(PLAIN) - 1)
        assert len(line) == n and masks(lc, guard, line) is expected, n


def test_allowed_scan_limit_counts_from_the_word_not_from_the_line(lc, guard):
    assert masks(lc, guard, "a" * 600 + " " + PLAIN) is True


LONGER_ORACLE_ROWS = [
    r"w|w\.corp(?=\.)",
    r"w|w\.cor\B",
    r"w(?:\.\w+)*?",
    r"w|w zq|w zq host",
    r"(?<=a )w|w\.x",
    r"w(?=\.)|w\.\w+(?=\.)",
    r"(?i)w|W\.CORP",
    r"w|w\.corp(?!\.)",
    r"(?:w|w\.corp)(?=\.net)",
]
LONGER_ORACLE_LINES = [
    "x w.corp.net y",
    "x w.corp y",
    "a w.x",
    "x w zq host",
    "x w",
    "w.corp.net",
    "x w.cor",
    "w.corp.net.",
    "x W.CORP.net",
    "wzq w.corp",
]


@pytest.mark.parametrize("pattern", LONGER_ORACLE_ROWS)
def test_allowed_longer_match_check_agrees_with_an_independent_oracle(lc, guard, pattern):
    """The oracle tests every end separately by a lookbehind anchored at that absolute end (the other way to make the question exact); the check under test asks once, by a lookahead."""
    rx = guard.Rule("agent-name", pattern, "", "x", "overlay.tsv:1").rx
    body = re.sub(r"^(\(\?[a-z]+\))+", "", pattern)
    for line in LONGER_ORACLE_LINES:
        for m in lc.iter_matches(rx, line):
            start, end = m.span()
            oracle = any(
                re.compile(f"(?:{body})(?<=\\A(?s:.){{{q}}})", rx.flags).match(line, p)
                for p in range(start, end)
                for q in range(end + 1, len(line) + 1)
            )
            assert lc.longer_match_exists(rx, line, start, end) is oracle, (pattern, line, start, end)


# ---------------------------------------------------------------------------------------------------------------------------------- a lookaround in an authored row means context is part of the term
DOTQ = "dotquill"
LOOKAROUND_PATTERNS = [
    (r"quillmarr(?=\.corp)", True),
    (r"(?<=zq\.)quillmarr", True),
    (r"quillmarr(?!x)", True),
    (r"(?<!zq)quillmarr", True),
    (r"quillmarr|(?:zq(?=x))", True),
    (r"(?:quillmarr(?:zq(?=x))?)+", True),
    (r"(?>quillmarr(?<=r))", True),
    (r"(?P<n>quillmarr)(?(n)(?=x)|y)", True),
    (r"(?x) quillmarr (?= x )", True),
    (r"quillmarr", False),
    (r"quillmarr|marr\.corp", False),
    (r"quillmarr(?:\.corp)??", False),
    (r"\(\?=x\)quillmarr", False),  # the text of a lookahead, escaped: not one
    (r"[(?=]quillmarr", False),
    (r"(?i)quillmarr", False),
    (r"quillmarr\b", False),  # a boundary is not a lookaround
    ("(", True),  # unparsable: stays red
]


@pytest.mark.parametrize(("pattern", "expected"), LOOKAROUND_PATTERNS)
def test_allowed_lookaround_in_an_authored_pattern_is_found_by_walking_the_parsed_pattern(lc, guard, pattern, expected):
    try:
        rule = rule_of(guard, pattern)
    except Exception:  # an unparsable pattern cannot be a Rule: the walk is given the pattern text
        rule = None
    got = lc.pattern_has_lookaround(pattern, 0) if rule is None else lc.authored_lookaround(rule)
    assert got is expected, pattern


def rule_of(guard, pattern, **kw):
    return guard.Rule("agent-name", pattern, "x", "an invented rule", kw.pop("source", "overlay.tsv:1"), **kw)


MASK_ROWS = [
    (r"quillmarr(?=\.corp)", "x Quillmarr.corp y", False),
    (r"(?<=zq\.)quillmarr", "x zq.Quillmarr y", False),
    (r"quillmarr(?!x)", "x Quillmarr y", False),
    (r"quillmarr|\(\?=x\)", "x Quillmarr y", True),  # the escaped TEXT of a lookahead is not one: a text search would get this wrong
    (r"quillmarr\b", "x Quillmarr y", True),
    (r"quillmarr", "x Quillmarr y", True),
]


@pytest.mark.parametrize(("pattern", "line", "expected"), MASK_ROWS)
def test_allowed_mask_never_suppresses_a_lookaround_row_and_still_suppresses_a_plain_one(lc, guard, pattern, line, expected):
    assert masks(lc, guard, line, word=QM, pattern=pattern) is expected


def test_allowed_generated_rule_with_the_guards_own_boundary_wrapper_is_still_suppressible(lc, guard):
    ((pattern, flags),) = guard._term_regex(["quillmarr-architect"], None, None)
    assert "(?<!" in pattern and "(?!" in pattern  # the real wrapper does hold lookarounds
    generated = guard.Rule(
        "neutrality-agent-id",
        pattern,
        "quillmarr-architect",
        "a generated id",
        "neutrality-terms",
        flags=flags,
        generated=True,
        ident="quillmarr-architect",
    )
    assert lc.authored_lookaround(generated) is False
    mask = lc.AllowedMask([entry("quillmarr-architect", ("neutrality-agent-id",))])
    assert mask.suppresses(generated, "ask quillmarr-architect.") is True
    # the same pattern as an overlay row (generated=False) IS a lookaround row
    assert (
        lc.authored_lookaround(guard.Rule("neutrality-agent-id", pattern, "quillmarr-architect", "x", "overlay.tsv:1", flags=flags)) is True
    )


def test_allowed_row_with_a_lookahead_stays_red_end_to_end_and_the_word_alone_is_not_a_finding(tmp_path, server):
    server.overlay["private/allowdot.tsv"] = row(rf"{DOTQ}(?=\.corp)", f"a {DOTQ}.corp host", "agent-name").encode()
    red = run_with(tmp_path / "a", server, [], body=f"see {DOTQ.capitalize()}.corp today", raw=json.dumps([entry(DOTQ.capitalize())]))
    assert red.returncode == 1 and per_rule(red) == {"agent-name": 1}, out(red)
    words_absent(red, DOTQ)
    alone = run_with(tmp_path / "b", server, [], body=f"see {DOTQ.capitalize()} today", raw=json.dumps([entry(DOTQ.capitalize())]))
    assert alone.returncode == 0, out(alone)  # the row needs the dot-joined host to match at all


# ---------------------------------------------------------------------------------------------------------------------------------- the work bounds
def dense(n, word=PLAIN):
    return " ".join([word] * n)


def test_allowed_bounds_are_64_candidates_per_row_per_line_and_4096_compiled_checks_per_run(lc):
    assert lc.MAX_CANDIDATES_PER_LINE == 64 and lc.MAX_COMPILED_CHECKS == 4096


def test_allowed_sixty_four_occurrences_on_a_line_are_suppressed_and_sixty_five_stay_red(lc, guard):
    assert masks(lc, guard, dense(64)) is True
    assert masks(lc, guard, dense(65)) is False


def test_allowed_per_line_bound_compiles_nothing_for_the_rest_of_the_line(lc, guard):
    mask = lc.AllowedMask([entry(PLAIN)])
    assert mask.suppresses(rule(guard, PLAIN), dense(500)) is False
    assert len(mask.checks.compiled) <= lc.MAX_CANDIDATES_PER_LINE and mask.lines_over == 1


def test_allowed_run_bound_is_4096_compiled_checks_and_the_next_one_stays_red(lc, guard):
    rx = rule(guard, PLAIN).rx
    cache = lc.CheckCache()
    for i in range(1, lc.MAX_COMPILED_CHECKS + 1):  # a distinct tail each time: a distinct compiled check
        line = PLAIN + "." * i
        assert lc.longer_match_exists(rx, line, 0, len(PLAIN), cache) is False
    assert len(cache.compiled) == 4096 and cache.reached is False
    assert lc.longer_match_exists(rx, PLAIN + "." * 4097, 0, len(PLAIN), cache) is True and cache.reached is True
    assert len(cache.compiled) == 4096
    assert lc.longer_match_exists(rx, PLAIN + ".", 0, len(PLAIN), cache) is False  # a check already compiled still answers


def test_allowed_bounds_print_one_counts_only_line_end_to_end(tmp_path, server):
    lines = "\n".join(f"see {PLAIN}" + "." * i for i in range(1, 8))  # seven distinct tails
    red = run_with(tmp_path / "a", server, [entry(PLAIN)], body=lines, constants={"MAX_COMPILED_CHECKS": 3})
    assert red.returncode == 1 and per_rule(red) == {"agent-name": 4}, out(red)
    bound = [x for x in listed(red) if x.startswith("leak-check allowed-terms bound:")]
    assert bound == [
        "leak-check allowed-terms bound: compiled-checks=3 of 3, lines-over-64-candidates=0; the affected findings stay red"
    ], bound
    words_absent(red, PLAIN)
    ok = run_with(tmp_path / "b", server, [entry(PLAIN)], body=lines, constants={"MAX_COMPILED_CHECKS": 4096})
    assert ok.returncode == 0 and "allowed-terms bound" not in out(ok), out(ok)


def test_allowed_per_line_bound_end_to_end(tmp_path, server):
    green = run_with(tmp_path / "a", server, [entry(PLAIN)], body=dense(64))
    assert green.returncode == 0 and "allowed-terms bound" not in out(green), out(green)
    red = run_with(tmp_path / "b", server, [entry(PLAIN)], body=dense(65))
    assert red.returncode == 1 and per_rule(red) == {"agent-name": 1}, out(red)
    assert "leak-check allowed-terms bound: compiled-checks=" in out(red) and "lines-over-64-candidates=1" in out(red)
    words_absent(red, PLAIN)


# ---------------------------------------------------------------------------------------------------------------------------------- the row shapes the delta review probed
# (name, pattern, line, expected verdict of the mask for the allowed word `Quillmarr`); the verdicts are the ones the review measured and this code gives.
ROW_SHAPES = [
    ("B6 atomic group, alternation", "(?>quillmarr|quillmarr\\.corp)", "x Quillmarr.corp y", True),
    ("N1 backreference to own group", "(q)uillmarr(?:\\.\\1orp)?", "x Quillmarr.qorp y", False),
    ("N1b backref, lazy", "(q)uillmarr(?:\\.\\1orp)??", "x Quillmarr.Qorp y", False),
    ("N2 conditional on optional group", "(zq\\.)?quillmarr(?(1)|(?:\\.corp)??)", "x Quillmarr.corp y", False),
    ("N2b conditional yes-branch longer", "(q)?uillmarr|(q)uillmarr(?(2)\\.corp)", "x Quillmarr.corp y", False),
    ("N3 atomic: short then long outside", "(?>quillmarr)(?:\\.corp)??", "x Quillmarr.corp y", False),
    ("N3b possessive lazy outer", "quillmar++(?:\\.corp)??", "x Quillmarr.corp y", False),
    ("N4 dollar in long alt (line end)", "quillmarr|quillmarr\\.corp$", "x Quillmarr.corp", False),
    ("N4b \\Z in long alt", "quillmarr|quillmarr\\.corp\\Z", "x Quillmarr.corp", False),
    ("N4c (?m) $ in long alt", "(?m)quillmarr|quillmarr\\.corp$", "x Quillmarr.corp", False),
    ("N4d dollar before trailing newline", "quillmarr|quillmarr\\.corp$", "x Quillmarr.corp\n", False),
    ("N5 leading (?i) lifted, alt", "(?i)quillmarr|quillmarr\\.corp", "x Quillmarr.corp y", False),
    ("N5b two leading flags", "(?s)(?i)quillmarr|quillmarr.corp", "x Quillmarr\ncorp", False),
    ("N5c scoped flag group mid-pattern", "quillmarr|(?-i:QUILLMARR)\\.corp", "x Quillmarr.corp y", True),
    ("N5d scoped (?i:) mid, long alt", "(?-i:Q)uillmarr|(?i:quillmarr\\.corp)", "x Quillmarr.corp y", False),
    ("N6 verbose, trailing comment", "(?x) quillmarr | quillmarr \\. corp  # the host", "x Quillmarr.corp y", False),
    ("N6b verbose, inner comment+newline", "(?x) quillmarr  # short\n | quillmarr\\.corp", "x Quillmarr.corp y", False),
    ("N6c verbose with escaped space", "(?x)quillmarr|quillmarr\\ zqvault", "x Quillmarr zqvault y", False),
    ("N6d verbose, # in class", "(?x)quillmarr|quillmarr[#]corp", "x Quillmarr#corp y", False),
    ("N7 kelvin sign fold under (?i)", "quillmarr|quillmarr\\.Key", "x Quillmarr.key y", False),
    ("N7b long-s fold", "quillmarr|quillmarr\\.ſecret", "x Quillmarr.Secret y", False),
    ("N8 wrapping: top-level alternation", "zz|quillmarr|quillmarr\\.corp", "x Quillmarr.corp y", False),
    ("N8b pattern ends in backslash-escaped )", "quillmarr|quillmarr\\)", "x Quillmarr) y", False),
    ("N8c pattern with (?#comment) at end", "quillmarr|quillmarr\\.corp(?#c)", "x Quillmarr.corp y", False),
    ("N8d leading (?#) then (?i)", "(?#c)(?i)quillmarr|quillmarr\\.corp", "x Quillmarr.corp y", False),
    ("N8e \\A anchor long alt", "quillmarr|\\Ax Quillmarr\\.corp", "x Quillmarr.corp y", False),
    ("N9 empty-match alt + longer", "|quillmarr\\.corp", "x Quillmarr.corp y", False),
    ("N10 \\b at end of long alt", "quillmarr|quillmarr\\.cor\\b", "x Quillmarr.cor y", False),
    ("N11 \\B in short alt (no-op)", "quillmarr(?:\\.corp)?\\b|x", "Quillmarr.corp y", False),
]


@pytest.mark.parametrize(("name", "pattern", "line", "expected"), ROW_SHAPES, ids=[r[0].split()[0] for r in ROW_SHAPES])
def test_allowed_mask_verdict_on_each_row_shape_the_review_probed(lc, guard, name, pattern, line, expected):
    assert masks(lc, guard, line, word=QM, pattern=pattern) is expected, name


# ---------------------------------------------------------------------------------------------------------------------------------- the overlay's contexts are authored regex too
CONTEXT_FRAGMENTS = [
    (r"(?=quillmarr(?:\.zqvault|$))", True),
    (r"(?<=zq\.)", True),
    (r"(?!x)", False),
    (r"(?<!zq)", False),
    (r"(?!x)(?<![a-z])", False),
    (r"(?!(?<=\.)(?i:zorp_store)(?![A-Za-z0-9]))", True),  # a positive lookbehind nested inside a negative lookahead
    (r"(?!(?=x))", True),
    (r"(?:a(?=b))?", True),
    (r"(?:a|(?:b(?<=c)))", True),
    (r"(", True),  # unparsable
    (r"[(?=]", False),
    (r"\(\?=x\)", False),
    (r"(?<![A-Za-z0-9])(?![A-Za-z0-9])", False),
]


@pytest.mark.parametrize(("fragment", "expected"), CONTEXT_FRAGMENTS)
def test_allowed_context_fragment_with_a_positive_lookaround_at_any_depth_marks_its_id_unsafe(lc, fragment, expected):
    assert lc.context_unsafe_ids({"quillmarr": [fragment], "Other": ["(?!y)"]}) == (frozenset({"quillmarr"}) if expected else frozenset())


def generated(guard, term, *, word_ids=None, contexts=None):
    ((pattern, flags),) = guard._term_regex([term], contexts, word_ids)[:1]
    return guard.Rule("neutrality-agent-id", pattern, term, "a generated id", "neutrality-terms", flags=flags, generated=True, ident=term)


def test_allowed_generated_rule_whose_id_has_a_positive_context_is_never_suppressed(lc, guard):
    ctx = {"quillmarr": [r"(?=quillmarr(?:\.zqvault|$))"]}
    rule_ = generated(guard, "quillmarr", contexts=ctx)
    assert (
        lc.AllowedMask([entry(QM, ("neutrality-agent-id",))], lc.context_unsafe_ids(ctx)).suppresses(rule_, "to Quillmarr.zqvault today")
        is False
    )
    assert (
        lc.AllowedMask([entry(QM, ("neutrality-agent-id",))]).suppresses(rule_, "to Quillmarr.zqvault today") is True
    )  # the hole this closes


def test_allowed_generated_rule_with_a_negative_only_context_is_still_suppressible(lc, guard):
    ctx = {"quillmarr": [r"(?!zq\.)"]}
    unsafe = lc.context_unsafe_ids(ctx)
    assert unsafe == frozenset()
    assert (
        lc.AllowedMask([entry(QM, ("neutrality-agent-id",))], unsafe).suppresses(
            generated(guard, "quillmarr", contexts=ctx), "ask Quillmarr now"
        )
        is True
    )


def test_allowed_generated_word_id_wrapper_with_its_own_positive_lookbehind_is_still_suppressible(lc, guard):
    rule_ = generated(guard, "notice", word_ids=["notice"])
    assert "(?<=/)" in rule_.rx.pattern  # the guard's own segment edge is a positive lookbehind
    assert lc.AllowedMask([entry("notice", ("neutrality-agent-id",))]).suppresses(rule_, "see /notice/ now") is True


def test_allowed_generated_rule_with_no_ident_stays_red(lc, guard):
    rule_ = guard.Rule("neutrality-agent-id", "quillmarr", "quillmarr", "x", "neutrality-terms", generated=True)
    assert lc.AllowedMask([entry("quillmarr", ("neutrality-agent-id",))]).suppresses(rule_, "ask quillmarr now") is False


CONTEXT_POSITIVE = json.dumps({"quillmarr": [r"(?=quillmarr(?:\.zqvault|$))"]}).encode()


def test_allowed_positive_context_end_to_end_the_lint_refuses_the_word_and_a_negative_context_does_not(tmp_path, server):
    with_ids(server, STEM)
    cap = STEM.capitalize()
    server.overlay[CONTEXTS_PATH] = CONTEXT_POSITIVE
    p = run_with(tmp_path / "a", server, [entry(cap, ("neutrality-agent-id",))], body=f"deploy to {cap}.zqvault today")
    assert p.returncode == 1 and "(allowed-terms-lint)" in p.stdout, out(p)
    assert (
        "entry 0: a finding of a generated rule of family neutrality-agent-id whose context holds a positive lookaround is never suppressed"
        in out(p)
    ), out(p)
    words_absent(p, STEM, cap)
    server.overlay[CONTEXTS_PATH] = json.dumps({STEM: [r"(?!zq\.)"]}).encode()
    ok = run_with(tmp_path / "b", server, [entry(cap, ("neutrality-agent-id",))], body=f"ask {cap} now")
    assert ok.returncode == 0 and "suppressed=1 per family: {'neutrality-agent-id': 1}" in out(ok), out(ok)
