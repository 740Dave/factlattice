"""The wiring lint of this repository's calling file (the lint of the calling file): leak-check.yml calls the shared leak-check workflow and does nothing else.

The check is `caller_findings` of tests/test_public_workflows_lint.py, a function over a PARSED workflow. The mutation table below hands it one planted bad shape per refused case,
as an in-memory copy of the parsed real file (no child process, no file written), and each plant must be red with exactly its own rule; the real file must pass, and every plant's
test checks that control first, so a plant cannot be red because the base was already wrong.
"""

import copy
import json
import re

import pytest

from tests.test_public_workflows_lint import (
    CALLER_FILES,
    CALLER_PERMISSIONS,
    CALLER_RULES,
    CALLER_SECRET_EXCEPTION_NAMES,
    CALLER_TARGET,
    LC,
    OVERLAY_SECRET,
    caller_findings,
    events,
    l2_findings,
    l2_secret_findings,
    l3_findings,
    load_text,
    public_texts,
    trigger_findings,
)

JOB = CALLER_FILES[LC]
SHA40 = "0123456789abcdef0123456789abcdef01234567"  # a made-up sha for plants; never compared with the real pin
GOOD_ENTRY = {"word": "examplevalue", "families": ["agent-name"], "citation": "https://example.invalid/policy"}


def real():
    return load_text(public_texts()[LC])


def on_of(wf):
    return wf["on"] if "on" in wf else wf[True]


def job_of(wf):
    return wf["jobs"][JOB]


def codes(found):
    return {m.group(1) for f in found for m in [re.match(r"CALLER [^:]+: \[([a-z-]+)\]", f)] if m}


def with_terms(wf, value):
    job_of(wf)["with"] = {"allowed_terms": value}


def set_pin(wf, pin):
    job_of(wf)["uses"] = f"{CALLER_TARGET}@{pin}"


def set_types(wf, types):
    on_of(wf)["pull_request_target"]["types"] = types


def add_job(wf):
    wf["jobs"]["second"] = copy.deepcopy(job_of(wf))


def swap_trigger(wf, name):
    on = on_of(wf)
    on[name] = on.pop("pull_request_target")


# One planted defect per refused case of the calling file; each must be red with exactly the rule(s) named.
MUTATIONS = {
    "pin is a branch": (lambda wf: set_pin(wf, "main"), {"pin"}),
    "pin is a tag": (lambda wf: set_pin(wf, "v1.4.0"), {"pin"}),
    "pin is a short sha": (lambda wf: set_pin(wf, SHA40[:7]), {"pin"}),
    "pin is a 39-digit sha": (lambda wf: set_pin(wf, SHA40[:39]), {"pin"}),
    "pin is a 41-digit sha": (lambda wf: set_pin(wf, SHA40 + "a"), {"pin"}),
    "pin has an upper-case digit": (lambda wf: set_pin(wf, SHA40.replace("a", "A")), {"pin"}),
    "pin is missing": (lambda wf: job_of(wf).update(uses=CALLER_TARGET), {"uses"}),
    "calls another file": (lambda wf: job_of(wf).update(uses=f"example/other/.github/workflows/x.yml@{SHA40}"), {"uses"}),
    "a step is present": (lambda wf: job_of(wf).update(steps=[{"run": "true"}]), {"steps"}),
    "a checkout of the PR head is present": (
        lambda wf: job_of(wf).update(
            steps=[{"uses": "actions/checkout@" + SHA40, "with": {"ref": "${{ github.event.pull_request.head.sha }}"}}]
        ),
        {"steps"},
    ),
    "a second secret is passed": (lambda wf: job_of(wf)["secrets"].update(OTHER_TOKEN="${{ secrets.OTHER_TOKEN }}"), {"secret-extra"}),
    "secrets inherit": (lambda wf: job_of(wf).update(secrets="inherit"), {"secrets-inherit"}),
    "no secret is passed": (lambda wf: job_of(wf).pop("secrets"), {"secrets"}),
    "the secret is passed under another expression": (
        lambda wf: job_of(wf)["secrets"].update({OVERLAY_SECRET: "${{ secrets.OTHER_TOKEN }}"}),
        {"secrets"},
    ),
    "environment is set": (lambda wf: job_of(wf).update(environment="leak-check"), {"environment"}),
    "allowed_terms is an expression": (lambda wf: with_terms(wf, "${{ vars.TERMS }}"), {"allowed-terms-literal"}),
    "allowed_terms is a YAML list, not a string": (lambda wf: with_terms(wf, [GOOD_ENTRY]), {"allowed-terms-literal"}),
    "allowed_terms is not JSON": (lambda wf: with_terms(wf, "not json"), {"allowed-terms-literal"}),
    "allowed_terms is an object": (lambda wf: with_terms(wf, json.dumps(GOOD_ENTRY)), {"allowed-terms-literal"}),
    "an allowed_terms entry has no families": (
        lambda wf: with_terms(wf, json.dumps([{k: v for k, v in GOOD_ENTRY.items() if k != "families"}])),
        {"allowed-terms-entry"},
    ),
    "an allowed_terms entry has an empty families list": (
        lambda wf: with_terms(wf, json.dumps([{**GOOD_ENTRY, "families": []}])),
        {"allowed-terms-entry"},
    ),
    "an allowed_terms entry has no citation": (
        lambda wf: with_terms(wf, json.dumps([{k: v for k, v in GOOD_ENTRY.items() if k != "citation"}])),
        {"allowed-terms-entry"},
    ),
    "an allowed_terms entry has an empty citation": (
        lambda wf: with_terms(wf, json.dumps([{**GOOD_ENTRY, "citation": " "}])),
        {"allowed-terms-entry"},
    ),
    "an allowed_terms entry has a further key": (
        lambda wf: with_terms(wf, json.dumps([{**GOOD_ENTRY, "note": "x"}])),
        {"allowed-terms-entry"},
    ),
    "another input is passed": (lambda wf: job_of(wf).update(**{"with": {"rules_sets": "x"}}), {"with-key"}),
    "the trigger is pull_request": (lambda wf: swap_trigger(wf, "pull_request"), {"trigger"}),
    "the trigger is push": (lambda wf: on_of(wf).update(push={"branches": ["main"]}), {"trigger"}),
    "the trigger is workflow_dispatch alone": (
        lambda wf: wf.update({"on": "workflow_dispatch"}) if "on" in wf else wf.update({True: "workflow_dispatch"}),
        {"trigger"},
    ),
    "a second job": (add_job, {"job-count"}),
    "the job is renamed": (lambda wf: wf["jobs"].update(renamed=wf["jobs"].pop(JOB)), {"job-count"}),
    "the types lack edited": (lambda wf: set_types(wf, ["opened", "synchronize", "reopened"]), {"types"}),
    "the types lack synchronize": (lambda wf: set_types(wf, ["opened", "reopened", "edited"]), {"types"}),
    "the types are absent": (lambda wf: on_of(wf).update(pull_request_target={}), {"types"}),
    "the workflow grants write permissions": (lambda wf: wf.update(permissions={"contents": "write"}), {"permissions"}),
    "the workflow has no permissions key": (lambda wf: wf.pop("permissions"), {"permissions"}),
    "the job asks for more than its caller grants": (lambda wf: job_of(wf)["permissions"].update(contents="write"), {"job-permissions"}),
    "the job has no permissions": (lambda wf: job_of(wf).pop("permissions"), {"job-permissions"}),
    "the job has an if": (lambda wf: job_of(wf).update(**{"if": "true"}), {"job-key"}),
    "the job has a runs-on": (lambda wf: job_of(wf).update(**{"runs-on": "ubuntu-latest"}), {"job-key"}),
    "the workflow has an env": (lambda wf: wf.update(env={"X": "y"}), {"workflow-key"}),
}


def test_the_real_calling_file_passes_and_the_table_covers_every_rule():
    assert caller_findings(LC, real()) == []
    # every rule but the YAML-feature one is exercised by at least one plant (that one has its own plants below)
    assert {c for _fn, cs in MUTATIONS.values() for c in cs} == set(CALLER_RULES) - {"yaml"}


def test_the_real_calling_file_pins_a_full_sha_and_the_shared_file_it_calls_is_in_the_set():
    """The pin is a 40-hex sha (the value moves with releases and is not asserted); the file it names is the shared file this repository ships."""
    job = job_of(real())
    target, _, pin = job["uses"].partition("@")
    assert target == CALLER_TARGET and re.fullmatch(r"[0-9a-f]{40}", pin), job["uses"]
    assert CALLER_TARGET.rsplit("/", 1)[1] in public_texts()


def test_the_real_calling_file_has_the_shape_of_the_requirement():
    wf = real()
    assert events(wf) == {"pull_request_target"} and on_of(wf) == {
        "pull_request_target": {"types": ["opened", "synchronize", "reopened", "edited"]}
    }
    assert wf["permissions"] == {} and list(wf["jobs"]) == [JOB]
    job = job_of(wf)
    assert set(job) == {"uses", "permissions", "secrets"}, sorted(job)
    assert job["permissions"] == CALLER_PERMISSIONS
    assert job["secrets"] == {OVERLAY_SECRET: "${{ secrets.OVERLAY_READ_TOKEN }}"}
    assert "concurrency" in wf


@pytest.mark.parametrize("what", sorted(MUTATIONS))
def test_the_caller_lint_is_red_on_each_planted_shape_with_its_own_rule(what):
    plant, expected = MUTATIONS[what]
    base = real()
    assert caller_findings(LC, base) == [], "the control (the real file) must pass first"
    wf = copy.deepcopy(base)
    plant(wf)
    found = caller_findings(LC, wf)
    assert codes(found) == expected, (what, found)
    assert all(f.startswith(f"CALLER {LC}: [") for f in found), found


def test_a_well_formed_allowed_terms_passes_and_a_finding_never_prints_an_entry():
    wf = real()
    with_terms(wf, json.dumps([GOOD_ENTRY]))
    assert caller_findings(LC, wf) == [], "the positive control: a literal list of complete entries passes"
    secret_word = "sentinelword"
    for entry in (
        {**GOOD_ENTRY, "word": secret_word, "families": []},
        {**GOOD_ENTRY, "word": secret_word, "citation": ""},
        {"word": secret_word},
    ):
        bad = real()
        with_terms(bad, json.dumps([entry]))
        found = caller_findings(LC, bad)
        assert found and not any(secret_word in f for f in found), found


YAML_TEXT_PLANTS = {
    "a duplicate key in the job": lambda t: t.replace(
        "    permissions:\n      contents: read\n", "    permissions:\n      contents: read\n    permissions:\n      contents: read\n", 1
    ),
    "an anchor and an alias": lambda t: t.replace("  leak-check:\n", "  leak-check: &c\n", 1) + "  other: *c\n",
}


@pytest.mark.parametrize("what", sorted(YAML_TEXT_PLANTS))
def test_the_caller_lint_reports_yaml_features_it_cannot_judge(what):
    text = public_texts()[LC]
    plant = YAML_TEXT_PLANTS[what](text)
    assert plant != text, "the plant's anchor is not in the file"
    assert caller_findings(LC, real()) == []
    assert "yaml" in codes(caller_findings(LC, load_text(plant)))


def test_the_calling_file_is_judged_as_a_caller_by_the_l2_rules_and_no_other_file_is_exempted():
    """The secret-holder rule (L2 (d)) hands the calling job to the caller lint and to nothing else: the same job in any other file, or a second job in the calling file, is still red."""
    assert l2_secret_findings(LC, real()) == [] and l2_findings(LC, real()) == [] and trigger_findings(LC, real()) == []
    assert CALLER_SECRET_EXCEPTION_NAMES == {(LC, JOB)}
    # the hand-off: L2 (d) reports the calling job's defects through caller_findings (a planted `secrets: inherit` and a planted step each name their own rule)
    plant = real()
    job_of(plant).update(secrets="inherit", steps=[{"run": "true"}])
    assert {"secrets-inherit", "steps"} <= codes(l2_secret_findings(LC, plant))
    wf = real()
    add_job(wf)
    assert any("not its named holder" in f for f in l2_secret_findings(LC, wf)), l2_secret_findings(LC, wf)
    other = real()
    assert any("not its named holder" in f for f in l2_secret_findings("ci.yml", other)), "the caller job is exempt in its own file only"


@pytest.mark.parametrize("other", ["ci.yml", "merge-queue.yml", "other.yml", "shared-leak-check.yml"])
def test_the_l3_skip_is_for_the_calling_file_alone(other):
    """A `uses:` job named leak-check with no runs-on in any other file is a self-hosted-looking job to L3 and stays red; in the calling file it is skipped."""
    assert l3_findings(LC, real()) == [], "the control: the calling file's own job is skipped"
    found = l3_findings(other, real())
    assert any(f"self-hosted job {JOB!r}" in f for f in found), found
