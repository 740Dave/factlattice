"""The required leak check over a pull request's content (run by the shared workflow shared-leak-check.yml, which the `pull_request_target` caller leak-check.yml calls, as code of the pinned commit of this repository).

WHAT IT READS, AS DATA, THROUGH THE API (the job checks out the base repository only, and nothing here executes or imports anything from the pull request): the PR's title,
body and head branch name; every commit's message and its author and committer (each as `name <email>`); and every changed file's path and contents (the git blobs of the head
commit, read from the head repository). From the event file it reads two values only, `pull_request.number` and `pull_request.head.sha`; the head sha must equal the head the API
reports, both before the commit and file lists are read and again after (cause `head-moved`). The text is never put in a shell command, an environment variable, a file name or a
workflow command: it is decoded and handed to the guard's matcher.

HOW A FILE IS READ. UTF-8 (a byte order mark is dropped) and UTF-16 or UTF-32 with a byte order mark are decoded and scanned line by line. Anything else is the finding
`unscannable-file`, and so is a file the API did not return, a file over MAX_BLOB_BYTES, a compressed file or an archive (recognised by its first bytes), bytes that are not valid
UTF-8, and text holding a NUL byte (which includes UTF-16 with no mark). A binary or an image added by a PR therefore keeps the check red. The scope line counts them.

WHAT IT CHECKS WITH: the rules of tools/disclosure_guard.py of the BASE checkout (its structural rules, EVERY rules set of the overlay, and the generated
neutrality terms), loaded by the guard's own readers and run through the guard's own controls (every rule fires on its own control, or the run is refused). The
private rules live in a private overlay repository and are read through the API with ONE read-only token, the secret named OVERLAY_READ_TOKEN of the environment `leak-check`, which only this workflow's one job names (the comment workflow holds its own copy of a secret of the same name in its own environment `comment-containment`).
THE RULES SETS are every file `private/*.tsv` of the overlay (each read by the guard's own row reader), plus `private/neutrality-terms.json` (required) and
`private/neutrality-term-contexts.json` (optional). The overlay is read at the head of its default branch, resolved once when the run starts; every read is at that commit.
The required minimum is held here (REQUIRED_SETS and HELD_SET_DIGESTS; no option changes it): a run in which any of them is missing refuses, naming it by its identifier (below). Any OTHER
entry of `private/`, and any selected file that cannot be read or parsed, refuses the run, naming it by an identifier and never its contents. A caller cannot name or narrow the sets.
NO NAME TAKEN FROM THE OVERLAY'S LISTING IS EVER PRINTED (a file name there can hold a private word, and the log of a public repository is public). A set is printed as `set <first 12 hex of
the sha256 of its overlay path>` (`required set <...>` when its required status is held by digest), an unexpected entry as `unexpected entry <first 12 hex of the sha256 of its name> (<type>)`; the
only names printed are the four constants of this code (CODE_NAMES).
A rule's name is printed in every finding. A name from an overlay row that is matched by any loaded rule refuses the run (cause `rule-name-unsafe`, with a count and no name);
the fixed names of the built-in and the generated rules are not checked, being text of the base code. A row refused at load is reported without its name.

ALLOWED TERMS (the maintainers' ruling of 2026-11-27). The environment variable ALLOWED_TERMS holds a JSON list of entries `{"word", "families", "citation"}`: exact public words whose own findings are
suppressed AFTER matching. Every rule, the builtins included, runs on the unchanged text. A finding is suppressed only when every match of its rule on the line is a span that is EXACTLY one allowed word, in the
listed spelling (case-sensitive), whole under the word rule (a word is made of letters, digits, hyphens and underscores; a dot, a slash or a space is a boundary, but a span that continues across a dot is longer than
the word and is never suppressed), and the rule's family (its name) is one pinned for that word. A builtin rule (its `source` is `builtin`), a family that is not on PINNABLE_FAMILIES, a rule whose family cannot be told
and a finding with a longer match of the same rule (searched on the whole line, from inside the span to its end, up to MAX_TOKEN_SCAN characters from the span's start) are never suppressed. Neither is a finding of an overlay row whose own pattern holds a lookahead or lookbehind (the author made context part of the term; found by walking the parsed pattern, and an unparsable pattern counts as holding one); the lookarounds the guard adds around a generated id are not examined, but the overlay's contexts table is authored regex too: a generated rule whose id has a context fragment holding a POSITIVE lookahead or lookbehind at any depth (or one that cannot be parsed) is never suppressed, while a negative one only removes matches and does not matter. On every run the list is linted against every loaded rule: a word's own findings may fall only in the families pinned for it, no pin may name a family that
can never be pinned, the pin for the product-name family is held to the closed list of PRODUCT_NAME_PINS, and each citation must be well formed. A list that fails is a refusal (cause `allowed-terms-lint`) that names the
entry's index and the family, never the word; a list of the wrong shape is a refusal (cause `allowed-terms`). A suppression prints counts per family, never a word. The variable absent, or the list empty, suppresses nothing.

FAIL CLOSED. The neutrality terms are REQUIRED. The run FAILS (exit 1, a message naming the cause, never a term) when: the secret is absent or empty; the overlay cannot be read
(a refused token, a network error); a required set or the terms file is absent, or any set is empty, unreadable or has a row the guard refuses; an entry of `private/` that is not a selected file; the terms file is older than the
limit this run applies (`--max-terms-age-hours`, 192 in the workflow; the guard's own 6 hours when the option is absent), future-dated, partial, unparsable or fails its sha256;
a rule name is unsafe (above); the guard's controls fail; the event does not name a PR number and head sha; the head moved; the PR cannot be read in full (the API's own caps on
files and commits are not hidden: a count that disagrees with the PR's own count refuses). It never passes because nothing was checked.

THE FIRST LINE is the mode line, printed on every run, a refusal included: `neutrality terms: REQUIRED, sha256 <sha>, generated_at <time>, max age <N> h, overlay commit
<40 hex>, sets: <identifier>, <identifier>, ...` once the terms file is usable and fresh (release_prep's required line, plus the age limit this run applied, plus
the full id of the overlay commit the run read and every set loaded, each by the identifier above), `neutrality terms: REQUIRED, REFUSED (<cause>)` otherwise. It never reads NOT REQUIRED.

THE OUTPUT is rule names, counts and places, never a term and never PR text: a finding is `file <path>:<line>  [rule]` (the matched span of the path is masked), `title  [rule]`,
`branch  [rule]`, `body:<line>  [rule]`, `commit <12 hex>:<line>  [rule]` (the message), or `commit <12 hex> author  [rule]` / `commit <12 hex> committer  [rule]`. A path is printed
after any character outside `[A-Za-z0-9._/*-]` is replaced (`*` is the mask), so a file name cannot start a workflow command.

WHAT IT DOES NOT DO, stated once. It is a lexical tripwire over the named vocabulary: a name nobody added passes. It scans each changed file as a WHOLE (the guard's staged mode
scans added lines only), so a PR that touches a file already holding a hit is refused until the hit is gone. It does not read labels or comments (comments are another workflow's
job). KNOWN LIMITS: (1) the rule-name check tests each overlay rule name against the loaded rules' own patterns, so a name that spells a term differently from its pattern (for
example a hyphenated spelling) is not caught and would be printed; overlay rule names must be neutral words. (2) The fork owner's login, which GitHub writes into the message of a
later merge commit ("Merge pull request #N from <owner>/<branch>"), is not scanned; the branch name is.

THE DIGEST OUTPUT (the shared workflow's `pr_text_sha256`). On a GREEN run, and only then, one line `pr_text_sha256=<64 lower-case hex>` is appended to the file the environment variable GITHUB_OUTPUT names
(nothing else is ever written there): the digest of pr_text_sha256 over the title and body of the pull request exactly as the run read them and scanned them (the first read; the head was checked again after the lists were
read). It is written after the pull request was read in full and scanned with no finding. A refusal, a red run, a title or body that cannot be hashed (cause `pr-text-unhashable`) and a file that cannot be written (cause
`output-unwritable`) write NOTHING and fail the run, so the output reads as the empty string, which equals no digest. With GITHUB_OUTPUT not set (a local run) nothing is written. The digest is not printed.

Inputs, all from the environment the workflow sets: GITHUB_REPOSITORY (this repository), GITHUB_EVENT_PATH (the event's JSON; see above), GITHUB_TOKEN (read only),
OVERLAY_READ_TOKEN (the secret), LC_OVERLAY_REPO (the overlay repository, `owner/name`), GITHUB_API_URL, and, when set, GITHUB_OUTPUT (the file the digest line is appended to). The guard is read from `tools/disclosure_guard.py` under the current
directory (the base checkout) or `--base-root`.
"""

import argparse
import base64
import codecs
import functools
import hashlib
import importlib.util
import json
import math
import os
import pathlib
import re
import sys
import tempfile
import unicodedata
import urllib.parse

import gh_api

OVERLAY_SECRET = "OVERLAY_READ_TOKEN"
OVERLAY_REPO_ENV = "LC_OVERLAY_REPO"
DEFAULT_OVERLAY_REPO = "740Dave/factlattice-deploy"
# The overlay's private folder (the layout PUBLISHING.md gives it). The sets loaded are every `*.tsv` file of it (a rules set: rows of pattern, control, why, name), the terms file
# (required) and the contexts file (optional); anything else in the folder refuses the run. REQUIRED_SETS is the minimum a run must find, held here: a set leaves it only by a change
# to this file, never by an overlay commit.
OVERLAY_DIR = "private"
TERMS_SET = "private/neutrality-terms.json"
CONTEXTS_SET = "private/neutrality-term-contexts.json"
RULES_SET_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.tsv")
BARE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
BRANCH_RE = re.compile(r"[A-Za-z0-9._/@+-]+")
VOCABULARY_SET = "private/publish-vocabulary.tsv"
DENYLIST_SET = "private/disclosure-denylist.tsv"
REQUIRED_SETS = (VOCABULARY_SET, DENYLIST_SET, TERMS_SET)
CODE_NAMES = (VOCABULARY_SET, DENYLIST_SET, TERMS_SET, CONTEXTS_SET)  # the only overlay file names this code prints: they are constants here, not strings taken from the overlay
# Two more sets are required, held as the sha256 of the full overlay path (`private/<name>.tsv`) of each. The digests keep two public file names out of this file's plain text, so that the
# repository's own vocabulary does not fire on it. They are NOT confidentiality: the sha256 of a short, known name is reversed in one guess. Nothing secret may ever be added here on the
# strength of the hashing. A run that lacks one of these sets refuses and names it as `required set <first 12 hex of its digest>` (the maintainers' ruling of 2026-11-27).
HELD_SET_DIGESTS = ("d8b0df679417f5f01b9461473cf1b22dc45861ab5a1ed241faf0eb0d64c96790", "c2f52b256cd4e5b113ec006eef5ba3a7077ed3e17a3f6b2f08f1f2357060594a")
MAX_LISTING = 1000  # the contents API lists at most this many entries of a folder: a listing that long may be cut short

# ALLOWED_TERMS: exact public words whose own findings are suppressed AFTER matching (the maintainers' ruling of 2026-11-27). The caller passes a JSON list of entries
# {"word": <one exact spelling>, "families": [<rule families pinned for it>], "citation": <form below>} in the environment variable ALLOWED_TERMS. Absent, or "[]", suppresses nothing; anything
# unparsable or of the wrong shape fails the run closed.
ALLOWED_ENV = "ALLOWED_TERMS"
MAX_ALLOWED_ENTRIES = 200
ENTRY_KEYS = frozenset({"word", "families", "citation"})
# The families a word may ever be pinned for: a rule's family is its name (an overlay row's `name` field; the generated rules' fixed names). The list is closed and default-deny: the client-name family, the
# builtin rules (decided by their source, below) and every secret rule are not on it, so no entry can pin them. The family a finding belongs to that cannot be told is never suppressed.
PINNABLE_FAMILIES = frozenset({"agent-name", "neutrality-agent-id", "neutrality-corpus-id", "corpus-id", "product-name"})
NEVER_PINNED_FAMILIES = frozenset({"client-name"})  # named so that a refusal can say which family was refused; nothing else reads it
# The CLOSED list of words that may carry the product-name pin, each as the sha256 of its exact spelling, mapped to the families that word may pin. It is held in this pinned code and is not a caller
# input: an entry that pins product-name for a word whose digest is not here fails the run-time lint, however well formed its citation (the maintainers' ruling of 2026-11-27). The digests keep
# public names out of this file's plain text, so that the repository's own vocabulary does not fire on it. They are NOT confidentiality: the sha256 of a short, known word is reversed in one
# guess. Nothing secret may ever be added here on the strength of the hashing.
PRODUCT_NAME_PINS = {"0c9006152ee15502e85208692a6bbd2fac4a455d089a412a306453dda12840ca": ('product-name',), "5f8a8ae9c910b881b11f94991552741c24a70694dbeb553dd2ad03e440c98156": ('product-name',), "c8beaca4bc3aef6c5d8a240a1667b325724827b4f72a8e03cef7e0dff7d25d0c": ('product-name',), "b062dd28699c23978df58604259dbcedf3956f798214b95080d8f01b5d1d81c8": ('product-name',), "1aaa8ab75197756d091748ebcde3a2025e087348bcc9aaa62694259c0be7725a": ('agent-name', 'neutrality-agent-id', 'product-name')}
CITATION_REPO = r"https://github\.com/740Dave/[A-Za-z0-9_][A-Za-z0-9_.-]*"
CITATION_FORMS = (
    re.compile(CITATION_REPO),  # a repository root
    re.compile(CITATION_REPO + r"/blob/[0-9a-f]{40}/[A-Za-z0-9_][A-Za-z0-9_./-]*"),  # a file at a full sha
    re.compile(r"DEC-DSD-[0-9A-F]{6,}-D[0-9]+"),  # an answer id
)
MAX_PRINTED_PROBLEMS = 20
# The most characters of a line, counted from the start of a finding's span, that the mask searches for a longer match of the same rule. A line that runs further is not searched and its finding is not suppressed.
MAX_TOKEN_SCAN = 16384
# Two bounds on the work the mask does, so that a hostile pull request cannot slow the run: past MAX_CANDIDATES_PER_LINE occurrences of allowed-word candidates of one row on one line, that row's finding on that
# line stays red and nothing more is compiled for it; and once a run holds MAX_COMPILED_CHECKS compiled check patterns, every candidate that needs a new one stays red and the run prints one counts-only line.
MAX_CANDIDATES_PER_LINE = 64
MAX_COMPILED_CHECKS = 4096
MAX_UNEXPECTED_NAMED = 10
MAX_BLOB_BYTES = 25 * 1024 * 1024
MAX_LISTED = 200
# the mode lines: release_prep's LINE_REQUIRED and its required REFUSED form (a test compares them with that tool's text)
LINE_REQUIRED = "neutrality terms: REQUIRED, sha256 {sha}, generated_at {at}"
# The guard's refusal of a row whose pattern misses its own control reads `rule [<name>] does not match its own control (refused at load)`, and <name> is the overlay author's free
# text: it can hold a `]`. So the match runs up to the guard's FIXED suffix, not to the first `]` (greedy: a name holding the suffix itself still ends at the last one).
REDACT_NAME = re.compile(r"rule \[.*\] does not match its own control")
LINE_REFUSED = "neutrality terms: REQUIRED, REFUSED ({cause})"
LINE_AGE = ", max age {hours} h"  # appended to the REQUIRED line: the age limit this run applied
LINE_OVERLAY = ", overlay commit {commit}, sets: {sets}"  # appended after it: the overlay commit the run read and every set loaded, by name
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
SHA_RE = re.compile(r"[0-9a-f]{40}")
SAFE_PATH = re.compile(r"[^A-Za-z0-9._/*-]")
# Files that are compressed or archives, by their first bytes (a tar's marker is at offset 257): they hold text this check cannot read, so they are findings, never a pass.
COMPRESSED_MAGIC = (
    b"\x1f\x8b",  # gzip
    b"PK\x03\x04",
    b"PK\x05\x06",
    b"PK\x07\x08",  # zip (and docx, jar, ...)
    b"BZh",  # bzip2
    b"\xfd7zXZ\x00",  # xz
    b"\x28\xb5\x2f\xfd",  # zstd
    b"7z\xbc\xaf\x27\x1c",  # 7z
    b"Rar!\x1a\x07",  # rar
    b"\x04\x22\x4d\x18",  # lz4
    b"\x1f\x9d",  # compress
    b"MSCF",  # cab
)


class Refusal(Exception):
    """A named reason to fail. `cause` is the short word of the mode line; the message never holds a term or PR text."""

    def __init__(self, cause, message):
        super().__init__(message)
        self.cause = cause


def load_guard(base_root):
    path = pathlib.Path(base_root) / "tools" / "disclosure_guard.py"
    if not path.is_file():
        raise Refusal("guard-missing", f"the base checkout has no tools/disclosure_guard.py under {base_root}")
    spec = importlib.util.spec_from_file_location("leak_check_guard", str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def read_repos(env):
    """-> (repo, overlay repo) from the environment. Refuses on a value that is not owner/name."""
    repo = env.get("GITHUB_REPOSITORY", "")
    if not REPO_RE.fullmatch(repo):
        raise Refusal("bad-input", "GITHUB_REPOSITORY is not owner/name")
    overlay_repo = env.get(OVERLAY_REPO_ENV) or DEFAULT_OVERLAY_REPO
    if not REPO_RE.fullmatch(overlay_repo):
        raise Refusal("bad-input", f"{OVERLAY_REPO_ENV} is not owner/name")
    return repo, overlay_repo


def read_secret(env, name, cause, what):
    """-> the value of the secret `name` in the environment. Refuses, with `cause` and a message that names the secret, when it is absent or empty."""
    secret = env.get(name, "")
    if not secret.strip():
        raise Refusal(cause, f"the secret {name} is not available to this job (absent or empty), so {what}")
    return secret


def read_tokens(env):
    """-> (the read-only token that reads the repository, the overlay secret). Shared by every workflow that reads the overlay's rules."""
    token = env.get("GITHUB_TOKEN", "")
    if not token:
        raise Refusal("no-token", "GITHUB_TOKEN is not set (the read-only token that reads the pull request)")
    return token, read_secret(
        env, OVERLAY_SECRET, "no-overlay-secret", "the private rules cannot be read; the check fails rather than pass without them"
    )


def read_inputs(env):
    """-> (repo, pr number, event head sha, overlay repo, github token, overlay token). Refuses on a malformed value; the overlay secret absent is the cause `no-overlay-secret`."""
    repo, overlay_repo = read_repos(env)
    ev = env.get("GITHUB_EVENT_PATH", "")
    try:
        pr_event = json.loads(pathlib.Path(ev).read_text(encoding="utf-8"))["pull_request"]
        number = pr_event["number"]
        head_sha = pr_event["head"]["sha"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Refusal("bad-input", "GITHUB_EVENT_PATH does not name an event with pull_request.number and pull_request.head.sha") from None
    if not isinstance(head_sha, str) or not SHA_RE.fullmatch(head_sha):
        raise Refusal("bad-input", "the event's pull_request.head.sha is not a 40-hex sha")
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        raise Refusal("bad-input", "the event's pull_request.number is not a positive integer")
    token, secret = read_tokens(env)
    return repo, number, head_sha, overlay_repo, token, secret


ENTRY_TYPES = ("file", "dir", "symlink", "submodule")


def printed_name(rel, digests):
    """-> how a set of the overlay is printed anywhere in the output. The four files whose names are constants of this code (CODE_NAMES) keep their paths. Every other set is
    `set <first 12 hex of the sha256 of its overlay path>`, or `required set <...>` when its digest is one of `digests`. No string taken from the overlay's listing is printed."""
    if rel in CODE_NAMES:
        return rel
    digest = hashlib.sha256(rel.encode("utf-8", "backslashreplace")).hexdigest()
    return ("required set " if digest in digests else "set ") + digest[:12]


def entry_id(name, kind):
    """-> `unexpected entry <first 12 hex of the sha256 of its name> (<type>)` for an entry of the private folder that is not a selected file. The type is printed only when it is one
    of ENTRY_TYPES (else `other`): the listing's own words are never printed."""
    digest = hashlib.sha256(str(name).encode("utf-8", "backslashreplace")).hexdigest()
    return f"unexpected entry {digest[:12]} ({kind if kind in ENTRY_TYPES else 'other'})"


def overlay_get(api, path, what, **kw):
    """-> (status, answer) of one read of the overlay. A stop or an exception of the client is reported by class only: `what` names the thing read, never its content."""
    try:
        return api.get(path, **kw)
    except (SystemExit, Exception) as exc:  # noqa: BLE001 -- the client raises SystemExit on a network failure; either way the overlay is unreadable
        raise Refusal("overlay-unreadable", f"{what} could not be read ({type(exc).__name__})") from None


def overlay_head(api):
    """-> the full id of the head commit of the overlay's default branch. Read once, when the run starts: every later read of the overlay is at this commit."""
    status, repo = overlay_get(api, "", "the overlay repository")
    branch = repo.get("default_branch") if status == 200 and isinstance(repo, dict) else None
    if not isinstance(branch, str) or not BRANCH_RE.fullmatch(branch):
        raise Refusal("overlay-unreadable", f"the overlay's default branch could not be read (HTTP {status})")
    status, commit = overlay_get(api, f"/commits/{urllib.parse.quote(branch, safe='/')}", "the overlay's default branch head")
    sha = commit.get("sha") if status == 200 and isinstance(commit, dict) else None
    if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
        raise Refusal("overlay-unreadable", f"the overlay's default branch head is not a full commit id (HTTP {status})")
    return sha


def select_sets(api, ref):
    """-> the names (paths in the overlay) of the files to load, sorted: every `private/*.tsv`, the terms file and the contexts file, as the folder lists them at `ref`. Refuses on an
    entry of the folder that is none of these (named by a digest of its name, never by the name or its content) and on a listing that cannot be read in full."""
    status, listing = overlay_get(api, f"/contents/{OVERLAY_DIR}?ref={ref}", "the overlay's private folder")
    if status == 404:
        raise Refusal("missing", f"the overlay has no {OVERLAY_DIR} folder")
    if status != 200 or not isinstance(listing, list) or not all(isinstance(e, dict) for e in listing):
        raise Refusal("overlay-unreadable", f"the overlay's private folder could not be listed (HTTP {status})")
    if len(listing) >= MAX_LISTING:
        raise Refusal("overlay-unreadable", "the overlay's private folder lists as many entries as the API returns at most, so it may be cut short")
    chosen, other = [], []
    for e in listing:
        name = e.get("name")
        rel = f"{OVERLAY_DIR}/{name}"
        is_file = e.get("type") == "file" and isinstance(name, str)
        if is_file and (RULES_SET_NAME.fullmatch(name) or rel in (TERMS_SET, CONTEXTS_SET)):
            chosen.append(rel)
        else:
            other.append(entry_id(name, e.get("type")))
    if other:
        other = sorted(set(other))
        named = ", ".join(other[:MAX_UNEXPECTED_NAMED]) + (f" and {len(other) - MAX_UNEXPECTED_NAMED} more" if len(other) > MAX_UNEXPECTED_NAMED else "")
        raise Refusal("unexpected-file", f"the overlay's private folder holds {len(other)} entr(ies) that are not a rules set: {named}; the contents are not read or printed")
    return sorted(chosen)


def read_set(api, rel, ref, target, shown):
    """Write the file `rel` of the overlay at `ref` to `target`. Refuses on any status but 200, naming the set as `shown` (a digest identifier)."""
    status, text = overlay_get(api, f"/contents/{rel}?ref={ref}", f"the overlay's {shown}", accept="application/vnd.github.raw+json", raw=True)
    if status != 200:
        raise Refusal("overlay-unreadable", f"the overlay's {shown} could not be read (HTTP {status})")
    target.write_bytes(text.encode("utf-8") if isinstance(text, str) else b"")


def absent_held_sets(chosen, digests):
    """-> the digests of HELD_SET_DIGESTS (or of `digests`) that no file of `chosen` hashes to."""
    present = {hashlib.sha256(rel.encode("utf-8")).hexdigest() for rel in chosen}
    return [d for d in digests if d not in present]


def fetch_overlay(api, dest, held_digests=HELD_SET_DIGESTS):
    """Write the overlay's sets into `dest` (a private temp folder) and return {commit, rules: {path: Path}, terms: Path, contexts: Path or None}. The head of the overlay's
    default branch is read once and every read is at that commit. Refuses on a required set (REQUIRED_SETS and `held_digests`) being absent, on an entry of the private folder
    that is not a selected file, and on any read error."""
    ref = overlay_head(api)
    chosen = select_sets(api, ref)
    for rel in REQUIRED_SETS:
        if rel not in chosen:
            raise Refusal("missing", f"the overlay has no {rel}")
    absent = absent_held_sets(chosen, held_digests)
    if absent:
        raise Refusal("missing", "the overlay has no " + ", ".join(f"required set {d[:12]}" for d in absent))
    out = {"commit": ref, "rules": {}, "terms": None, "contexts": None, "shown": {rel: printed_name(rel, held_digests) for rel in chosen}}
    for rel in chosen:
        key = {TERMS_SET: "terms", CONTEXTS_SET: "contexts"}.get(rel)
        target = pathlib.Path(dest) / (f"{key}.dat" if key else rel.rsplit("/", 1)[1])
        read_set(api, rel, ref, target, out["shown"][rel])
        if key:
            out[key] = target
        else:
            out["rules"][rel] = target
    return out


def set_label(rel, shown):
    """-> (the guard's label for the set's refusals, the label of its scope entry). The two sets every overlay holds keep the labels they had before the overlay held more (words of this
    code); every other set is labelled by its identifier `shown`."""
    return {VOCABULARY_SET: ("vocabulary file", "vocabulary"), DENYLIST_SET: ("denylist file", "denylist")}.get(rel, (shown, shown))


def load_rules(guard, files, base_root):
    """-> (rules, scan_rules, nload, scope fragments). `rules` is every rule (builtin first), for the controls; refuses on anything the publication gate refuses."""
    refusals = []
    first = [VOCABULARY_SET, DENYLIST_SET]  # the vocabulary and the denylist lead, as they always did; every other set follows, sorted
    order = first + sorted(r for r in files["rules"] if r not in first)
    states = []
    for rel in order:
        label, scope_label = set_label(rel, files["shown"][rel])
        st = guard._private_file_state(label, "the overlay", files["rules"][rel])
        st["scope_label"] = scope_label
        states.append(st)
        refusals += [REDACT_NAME.sub("rule [name withheld] does not match its own control", x) for x in st["refusals"]]  # a refused row's name is the author's free text
    v, d = states[:2]
    if v["sha256"] is not None and v["sha256"] == d["sha256"]:
        refusals.append("the vocabulary file and the denylist file have identical content (same sha256)")
    if refusals:
        raise Refusal("rules-unusable", "; ".join(refusals))
    nload = guard.load_neutrality(
        str(files["terms"]), str(files["contexts"]) if files["contexts"] else None, pathlib.Path(files["terms"]).parent
    )
    if nload.state != "loaded":
        cause = nload.terms.cause if nload.terms is not None and not nload.terms.ok else "unusable"
        raise Refusal(
            cause, f"the neutrality terms are unusable ({nload.problem})"
        )  # the guard's problem text names a cause and a field, never a term
    overlay_rules = [r for st in states for r in st["_rules"]]
    base = list(guard.BUILTIN_RULES) + overlay_rules
    unsafe = unsafe_rule_names(overlay_rules, base + nload.rules)
    if unsafe:
        raise Refusal(
            "rule-name-unsafe",
            f"{unsafe} rule name(s) are matched by a loaded rule, so printing a name could print a term; the names are not printed",
        )
    root = pathlib.Path(base_root)
    guard.exempt_shipped_names(nload, guard._tree_files(root), guard.load_excludes(root)[0], root)
    return base, nload, states


def unsafe_rule_names(overlay_rules, all_rules):
    """-> the number of distinct names of OVERLAY rules (the rows of every set) that some loaded rule matches. A rule name is printed in every finding, and an overlay author
    writes it freely: a name that holds a term would put the term in a public log. Counted, never listed. The built-in and generated rules' names are fixed text of the base code
    and are not checked (checking them would refuse every run when a generated id equals a word of one of them)."""
    names = {r.name for r in overlay_rules}
    return sum(1 for n in names if any(r.rx.search(n) for r in all_rules))


def read_json_object(pairs):
    """-> the dict of a JSON object's pairs. Refuses (ValueError) a repeated key: which of two values a reader keeps is not a choice to leave to the parser."""
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("a repeated key")
        out[k] = v
    return out


def entry_shape_problem(entry):
    """-> what is wrong with the SHAPE of one allowed-list entry, or None. Never quotes the entry."""
    if not isinstance(entry, dict) or set(entry) != ENTRY_KEYS:
        return "is not an object with exactly the keys word, families and citation"
    word, fams, cite = entry["word"], entry["families"], entry["citation"]
    if not isinstance(word, str) or not word or not all(is_word_char(c) for c in word):
        return "has a word that is not made of letters, digits, hyphens and underscores"
    if not isinstance(fams, list) or not fams or not all(isinstance(f, str) and f for f in fams) or len(set(fams)) != len(fams):
        return "has no pinned families, a family that is not text, or a family twice"
    if not isinstance(cite, str) or not cite:
        return "has no citation"
    return None


def parse_allowed_terms(env):
    """-> the entries of ALLOWED_TERMS as a list of {word, families, citation}. The variable absent, or the list empty, gives []. Refuses (cause `allowed-terms`) a value that is not JSON,
    not a list, longer than MAX_ALLOWED_ENTRIES, or holding an entry of the wrong shape (named by its index in the list, counting from 0; the entry is never quoted)."""
    raw = env.get(ALLOWED_ENV)
    if raw is None:
        return []
    try:
        doc = json.loads(raw, object_pairs_hook=read_json_object)
    except (ValueError, RecursionError):
        raise Refusal("allowed-terms", f"{ALLOWED_ENV} is not valid JSON (the value is not printed)") from None
    if not isinstance(doc, list) or len(doc) > MAX_ALLOWED_ENTRIES:
        raise Refusal("allowed-terms", f"{ALLOWED_ENV} is not a list of at most {MAX_ALLOWED_ENTRIES} entries")
    for i, entry in enumerate(doc):
        problem = entry_shape_problem(entry)
        if problem:
            raise Refusal("allowed-terms", f"{ALLOWED_ENV} entry {i} (counting from 0) {problem}")
    return doc


def is_word_char(ch):
    """The word rule's characters: letters, digits, hyphens and underscores (a combining mark counts, so a mark can never make a word whole). A dot, a slash, a space and the rest are boundaries."""
    return ch.isalnum() or ch in "-_" or unicodedata.category(ch).startswith("M")


def is_whole_word(text, start, end):
    """True when the span text[start:end] is not touched on either side by a character of a word."""
    return not (start > 0 and is_word_char(text[start - 1])) and not (end < len(text) and is_word_char(text[end]))


try:
    from re import _parser as sre_parse  # Python 3.11 and later
except ImportError:  # pragma: no cover -- an older interpreter
    import sre_parse
LOOKAROUND_OPS = frozenset({sre_parse.ASSERT, sre_parse.ASSERT_NOT})
POSITIVE_LOOKAROUND_OPS = frozenset({sre_parse.ASSERT})


def walk_has_lookaround(node, ops=LOOKAROUND_OPS):
    """True when a parsed pattern (or any list, tuple or sub-pattern inside it, at any depth, a negative lookaround's inside included) holds a node of `ops`: by default a lookahead or lookbehind, positive
    (ASSERT) or negative (ASSERT_NOT)."""
    if isinstance(node, sre_parse.SubPattern):
        return any(op in ops or walk_has_lookaround(av, ops) for op, av in node)
    if isinstance(node, (list, tuple)):
        return any(walk_has_lookaround(x, ops) for x in node)
    return False


@functools.lru_cache(maxsize=4096)
def pattern_has_lookaround(pattern, flags, positive_only=False):
    """True when the regex text `pattern` holds a lookahead or lookbehind (a POSITIVE one only, with `positive_only`), found by walking the parsed pattern (never by searching the text, so an escaped `(?=` or one
    in a character class is not one). A pattern that cannot be parsed counts as holding one."""
    try:
        return walk_has_lookaround(sre_parse.parse(pattern, flags), POSITIVE_LOOKAROUND_OPS if positive_only else LOOKAROUND_OPS)
    except LONGER_ERRORS:
        return True


def context_unsafe_ids(contexts):
    """-> the lower-case ids of the overlay's contexts table (`{id: [regex fragment, ...]}`) that have a fragment holding a POSITIVE lookahead or lookbehind at any depth (a positive one nested inside a negative
    one counts), or one that cannot be parsed (the maintainers' ruling of 2026-11-27). A context is an exclusion: a negative lookaround only removes matches. A positive one makes context part of the term, so the
    findings of that id's generated rules are never suppressed."""
    return frozenset(k for k, frags in (contexts or {}).items() if any(pattern_has_lookaround(f, 0, True) for f in frags))


def authored_lookaround(rule, context_unsafe=frozenset()):
    """True when `rule`'s findings are never suppressed because of a lookaround (the maintainers' ruling of 2026-11-27). An overlay row's pattern is its author's as written: any lookaround in it counts. A generated
    rule's pattern is the guard's own boundary lookarounds around an id (which no author wrote, and which are not examined) plus the fragments the overlay's contexts table puts before the id: it counts only when
    its id is in `context_unsafe` (a positive lookaround in a fragment), and a generated rule with no id to look up counts."""
    if rule.generated:
        return not isinstance(rule.ident, str) or rule.ident.lower() in context_unsafe
    return pattern_has_lookaround(rule.rx.pattern, rule.rx.flags)


LEADING_FLAGS = re.compile(r"\(\?[aiLmsux]+\)")
LONGER_ERRORS = (re.error, RecursionError, ValueError, OverflowError)


def compile_longer(rx, tail):
    """-> `rx`'s own pattern followed by a lookahead that holds only when at most `tail - 1` characters of the line remain, compiled with `rx`'s flags. Tried at a start p with `.match(line, p)` on
    the FULL line, it asks "does a match of this rule that starts at p end past the point where `tail` characters remain?", and the engine backtracks through every alternative to answer it, with every
    lookahead and lookbehind of the rule seeing the whole line. A leading global flag such as `(?i)` cannot sit inside a group, so it is lifted: the compiled flags already hold it. Raises re.error when the
    pattern cannot be wrapped (the caller treats that as a longer match)."""
    pat = rx.pattern
    while (m := LEADING_FLAGS.match(pat)) is not None:
        pat = pat[m.end() :]
    return re.compile(f"(?:{pat})(?=(?s:.{{0,{tail - 1}}})\\Z)", rx.flags)


class CheckCache:
    """The compiled check patterns of one run, by (rule pattern, tail). It holds at most MAX_COMPILED_CHECKS: asked for a new one past that, it records `reached` and gives None, and the candidate stays red.
    A pattern that cannot be wrapped is stored as False (so it is not compiled again) and also keeps its finding red."""

    def __init__(self):
        self.compiled = {}
        self.reached = False

    def get(self, rx, tail):
        key = (rx, tail)
        if key not in self.compiled:
            if len(self.compiled) >= MAX_COMPILED_CHECKS:
                self.reached = True
                return None
            try:
                self.compiled[key] = compile_longer(rx, tail)
            except LONGER_ERRORS:
                self.compiled[key] = False
        return self.compiled[key]


def longer_match_exists(rx, text, start, end, cache=None):
    """True when a match of `rx` that starts anywhere within text[start:end] ends past `end` (the maintainers' ruling of 2026-11-27). A regex returns the first match it finds, not the longest, so a row
    written as an alternation, with a lazy quantifier or with a lookahead on its longer form can report the bare word where a longer private term follows it. The question is asked exactly, on the full
    line (see compile_longer), from each start inside the span to the end of the line. A line that runs more than MAX_TOKEN_SCAN characters past `start` is not searched and counts as a longer match
    (the finding is not suppressed); so does any error in building or running the check, and a check the run's CheckCache is too full to compile."""
    if len(text) - start > MAX_TOKEN_SCAN:
        return True
    if end >= len(text):
        return False
    longer = (cache if cache is not None else CheckCache()).get(rx, len(text) - end)
    if not longer:
        return True
    try:
        return any(longer.match(text, p) for p in range(start, end))
    except LONGER_ERRORS:
        return True


def iter_matches(rx, text):
    """Every match of `rx` in `text`, one for each place a match can start (the overlapping ones too), so that no match is left unexamined behind a suppressed one."""
    pos = 0
    while pos <= len(text):
        m = rx.search(text, pos)
        if m is None:
            return
        yield m
        pos = m.start() + 1


class AllowedMask:
    """The after-match mask (the maintainers' ruling of 2026-11-27). Every rule runs on the unchanged text; a finding of a rule on a line is suppressed only when EVERY match of that rule
    on the line is a span that is EXACTLY one allowed word, in its listed spelling (case-sensitive); whole under the word rule; of a family pinned for that word. A builtin rule is told by its
    `source` and is never suppressed; neither is a rule whose family is not on PINNABLE_FAMILIES, nor a finding of an overlay row whose authored pattern holds a lookaround, nor one of a generated rule whose id has a context fragment holding a positive lookaround (see authored_lookaround and context_unsafe_ids), nor a finding with a longer match of the same rule on the line (see longer_match_exists). A rule whose family cannot be
    told is never suppressed. A span that equals the rule's own self-test string is suppressed like any other (a generated rule's control IS its id). The run's planted control is outside the mask: it runs
    in `planted_control_failures`, which takes no mask.
    `counts` is how many findings were suppressed, by family: counts only, never a word."""

    def __init__(self, entries=(), context_unsafe=frozenset()):
        self.context_unsafe = context_unsafe
        self.pins = {e["word"]: frozenset(e["families"]) for e in entries}
        self.counts = {}
        self.checks = CheckCache()
        self.lines_over = 0

    def span_allowed(self, rule, line, m):
        start, end = m.span()
        word = line[start:end]
        fams = self.pins.get(word)
        return fams is not None and rule.name in fams and is_whole_word(line, start, end) and not longer_match_exists(rule.rx, line, start, end, self.checks)

    def suppresses(self, rule, line):
        if not self.pins or rule.source == "builtin" or rule.name not in PINNABLE_FAMILIES or authored_lookaround(rule, self.context_unsafe):
            return False
        found, seen = False, 0
        for m in iter_matches(rule.rx, line):
            seen += 1
            if seen > MAX_CANDIDATES_PER_LINE:
                self.lines_over += 1
                return False
            if not self.span_allowed(rule, line, m):
                return False
            found = True
        if found:
            self.counts[rule.name] = self.counts.get(rule.name, 0) + 1
        return found


def citation_ok(cite):
    """True for the three forms of a citation (DEC-PRODUCT-NAME-EXEMPTION): a repository root, a file at a full sha, or an answer id. The check is offline: nothing is fetched."""
    if not any(form.fullmatch(cite) for form in CITATION_FORMS):
        return False
    return not any(seg in ("", ".", "..") for seg in cite.split("/")[3:])


def pin_problems(entry, shown):
    """-> what is wrong with the PINS of one entry, as phrases that name a family (only a recognised one, else `an unrecognised family`) and never the word."""
    fams, out = entry["families"], []
    out += [f"pins {f if f in shown else 'an unrecognised family'}, which can never be pinned" for f in fams if f not in PINNABLE_FAMILIES]
    listed = PRODUCT_NAME_PINS.get(hashlib.sha256(entry["word"].encode("utf-8")).hexdigest())
    if "product-name" in fams and (listed is None or "product-name" not in listed):
        out.append("pins product-name, and its word is not on the closed list")
    if listed is not None and not set(fams) <= set(listed):
        out.append("pins a family the closed list does not allow for its word")
    return out


def hit_problems(guard, rules, entry, context_unsafe=frozenset()):
    """-> what is wrong with the FINDINGS of one entry's word run through every loaded rule, the builtins and the generated rules included: a builtin fires, a family that is not pinned fires, or a row
    whose authored pattern holds a lookaround fires (its findings are never suppressed, so the word would be red on every run). Names a family, never the word."""
    out = []
    for r in guard._matches(rules, entry["word"]):
        if r.source == "builtin":
            out.append(f"a builtin rule ({r.name}) fires on it")
        elif r.name not in entry["families"]:
            out.append(f"a finding of family {r.name} is not pinned for it")
        elif authored_lookaround(r, context_unsafe):
            if r.generated:
                out.append(f"a finding of a generated rule of family {r.name} whose context holds a positive lookaround is never suppressed")
            else:
                out.append(f"a finding of a row of family {r.name} that holds a lookaround is never suppressed")
    return sorted(set(out))


def lint_allowed_terms(guard, rules, entries, context_unsafe=frozenset()):
    """The run-time allowed-list lint (the maintainers' ruling of 2026-11-27). Each entry is checked for the form of its citation, for its pins, and by running its word through every loaded rule: its
    findings may fall only in the families pinned for it. Refuses (cause `allowed-terms-lint`), naming the failing entries by INDEX and the rule family, never the word."""
    shown = PINNABLE_FAMILIES | NEVER_PINNED_FAMILIES | {r.name for r in guard.BUILTIN_RULES}
    problems = []
    for i, e in enumerate(entries):
        found = pin_problems(e, shown) + hit_problems(guard, rules, e, context_unsafe) + ([] if citation_ok(e["citation"]) else ["has a citation that is not well formed"])
        problems += [f"entry {i}: {x}" for x in found]
    if problems:
        tail = f" and {len(problems) - MAX_PRINTED_PROBLEMS} more" if len(problems) > MAX_PRINTED_PROBLEMS else ""
        raise Refusal("allowed-terms-lint", f"the allowed list fails the run-time lint ({len(problems)} problem(s); entries count from 0): " + "; ".join(problems[:MAX_PRINTED_PROBLEMS]) + tail)


def decode_text(data):
    """-> the text of a file's bytes, or None when it is not text this check can read: a compressed file or an archive (by magic bytes), bytes that are not valid UTF-8, UTF-8 with
    a byte order mark, UTF-16 or UTF-32 (with a mark), or text holding a NUL byte (UTF-16 with no mark, or a binary)."""
    if data.startswith(COMPRESSED_MAGIC) or data[257:262] == b"ustar":
        return None
    attempts = ["utf-8"]
    if data.startswith(codecs.BOM_UTF8):
        attempts = ["utf-8-sig"]
    elif data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        attempts = ["utf-32", "utf-16"]
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        attempts = ["utf-16"]
    for enc in attempts:
        try:
            text = data.decode(enc)
        except UnicodeDecodeError:
            continue
        return None if "\x00" in text else text
    return None


def decode_blob(blob):
    """-> bytes of a git blob answer, or None when it is not one."""
    if not isinstance(blob, dict) or blob.get("encoding") != "base64" or not isinstance(blob.get("content"), str):
        return None
    try:
        return base64.b64decode(blob["content"], validate=False)
    except ValueError:
        return None


def paged(api, path):
    try:
        return api.pages(path)
    except (SystemExit, Exception):  # noqa: BLE001 -- a client stop, or an answer that is not a list: the PR cannot be read in full
        raise Refusal("pr-unreadable", "a list of the pull request could not be read in full") from None


def person(side):
    """-> 'name <email>' of a commit's author or committer object as one line of text (an absent or odd object is empty text, which no rule matches)."""
    if not isinstance(side, dict):
        return ""
    return f"{side.get('name') or ''} <{side.get('email') or ''}>".replace("\n", " ")


def collect_pr(api, number, event_head_sha):
    """-> {title, body, branch, commits: [(sha, message, author, committer)], files: [(path, status, blob sha)], head_repo}. Reads only; refuses when the PR cannot be read in full
    or its head is not the head the event named."""
    status, pr = api.get(f"/pulls/{number}")
    if status != 200 or not isinstance(pr, dict):
        raise Refusal("pr-unreadable", f"the pull request could not be read (HTTP {status})")
    head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
    if head.get("sha") != event_head_sha:
        raise Refusal(
            "head-moved", "the pull request's head is not the head the event named (a push landed since); a newer run covers the new head"
        )
    head_repo = (head.get("repo") or {}).get("full_name") or ""
    if not REPO_RE.fullmatch(head_repo):
        raise Refusal("pr-unreadable", "the pull request's head repository is gone or unnamed, so its files cannot be read")
    commits = paged(api, f"/pulls/{number}/commits")
    files = paged(api, f"/pulls/{number}/files")
    if not all(isinstance(c, dict) for c in commits) or not all(isinstance(f, dict) for f in files):
        raise Refusal("pr-unreadable", "a list of the pull request holds an entry that is not an object")
    status2, again = api.get(f"/pulls/{number}")  # the head may have moved while the lists were read: read it again
    head2 = again.get("head") if status2 == 200 and isinstance(again, dict) and isinstance(again.get("head"), dict) else {}
    if head2.get("sha") != event_head_sha:
        raise Refusal(
            "head-moved", "the pull request's head changed while its commits and files were being read; a newer run covers the new head"
        )
    if len(commits) != pr.get("commits"):
        raise Refusal(
            "commits-incomplete", f"read {len(commits)} commit(s) of the {pr.get('commits')} the pull request has (the API caps the list)"
        )
    if len(files) != pr.get("changed_files"):
        raise Refusal(
            "files-incomplete",
            f"read {len(files)} file(s) of the {pr.get('changed_files')} the pull request changes (the API caps the list)",
        )
    return {
        "title": pr.get("title") or "",
        "body": pr.get("body") or "",
        "branch": head.get("ref") or "",
        "commits": [
            (
                c.get("sha", ""),
                (c.get("commit") or {}).get("message") or "",
                person((c.get("commit") or {}).get("author")),
                person((c.get("commit") or {}).get("committer")),
            )
            for c in commits
        ],
        "files": [(f.get("filename", ""), f.get("status", ""), f.get("sha", "")) for f in files],
        "head_repo": head_repo,
    }


def mask(guard, text, rules):
    return SAFE_PATH.sub("?", guard._mask(text, rules))


def findings_of(guard, rules, line, allow):
    """-> the rules whose findings on `line` stand: every rule that matches, with the guard's own predicate, minus those the mask `allow` (an AllowedMask, or None) suppresses."""
    return [r for r in guard._matches(rules, line) if not (allow is not None and allow.suppresses(r, line))]


def scan_text(guard, rules, text, allow=None):
    """-> [(line number (0 for a name), rule name)] over `text` line by line, with the guard's own predicate and, after it, the mask."""
    return [(n, r.name) for n, line in enumerate(text.splitlines(), 1) for r in findings_of(guard, rules, line, allow)]


def read_blob(api_head, blob_sha):
    """-> the file's text, or None when it cannot be had as text (not returned, over the limit, compressed, not UTF-8 or UTF-16)."""
    if not SHA_RE.fullmatch(blob_sha or ""):
        return None
    try:
        st, blob = api_head.get(f"/git/blobs/{blob_sha}")
        data = decode_blob(blob) if st == 200 else None
    except (SystemExit, Exception):  # noqa: BLE001
        return None
    if data is None or len(data) > MAX_BLOB_BYTES:
        return None
    return decode_text(data)


def scan_pr(guard, base, nload, api_head, pr, allow=None):
    """-> (findings [(kind, ident, line, rule)], files scanned). `base` is the rules without the generated ones; exempt files (the guard's own) are scanned with the non-builtin rules.
    Scanned: the title, body and head branch name, each commit's message, author and committer, each changed file's path and text."""
    rules = base + nload.rules
    non_builtin = [r for r in rules if r.source != "builtin"]
    out = []
    for _n, rule in scan_text(guard, rules, pr["title"], allow):
        out.append(("title", "", 0, rule))
    for _n, rule in scan_text(guard, rules, pr["branch"], allow):
        out.append(("branch", "", 0, rule))
    for n, rule in scan_text(guard, rules, pr["body"], allow):
        out.append(("body", "", n, rule))
    for sha, message, author, committer in pr["commits"]:
        ident = sha[:12] if SHA_RE.fullmatch(sha) else "unknown"
        out += [("commit", ident, n, rule) for n, rule in scan_text(guard, rules, message, allow)]
        out += [("commit", f"{ident} author", 0, rule) for _n, rule in scan_text(guard, rules, author, allow)]
        out += [("commit", f"{ident} committer", 0, rule) for _n, rule in scan_text(guard, rules, committer, allow)]
    scanned = 0
    for path, status, blob_sha in pr["files"]:
        if status == "removed":
            continue
        shown = mask(guard, path, rules)
        use = non_builtin if guard._is_exempt(path) else rules
        out += [("file", shown, 0, r.name) for r in findings_of(guard, use, path, allow)]
        scanned += 1
        text = read_blob(api_head, blob_sha)
        if text is None:
            out.append(("file", shown, 0, "unscannable-file"))
            continue
        out += [("file", shown, n, rule) for n, rule in scan_text(guard, use, text, allow)]
    return out, scanned


def rules_scope(states, nload, rule_count):
    """-> the part of a scope line that names the rules in force (counts and digests, never a term). Shared by every workflow that applies the overlay's rules."""

    def priv(st):
        return f"{st['scope_label']}: rules={st['rules']} rows={st['rows']} sha256={st['sha256']}"

    t = nload.terms
    return (
        f"{'; '.join(priv(st) for st in states)}; "
        f"neutrality-terms: agent-ids={len(t.agent_ids)} corpus-ids={len(t.corpus_ids)} sha256={t.sha256} generated_at={t.generated_at}; rules-total={rule_count}"
    )


def scope_line(pr, scanned, unscannable, states, nload, rule_count):
    return (
        f"leak-check scope: files-changed={len(pr['files'])} files-scanned={scanned} files-unscannable={unscannable} commits={len(pr['commits'])} "
        f"title=1 body=1 branch=1 commit-identities={2 * len(pr['commits'])}; " + rules_scope(states, nload, rule_count)
    )


def report(guard, findings):
    by_rule = {}
    for i, (kind, ident, line, rule) in enumerate(findings):
        label = {
            "title": "title",
            "branch": "branch",
            "body": f"body:{line}",
            "commit": f"commit {ident}" + (f":{line}" if "author" not in ident and "committer" not in ident else ""),
            "file": f"file {ident}:{line}",
        }[kind]
        if i < MAX_LISTED:
            print(f"  {label}  [{rule}]")
        by_rule[rule] = by_rule.get(rule, 0) + 1
    if len(findings) > MAX_LISTED:
        print(f"  ... {len(findings) - MAX_LISTED} more finding(s) not listed (the counts below cover all)")
    print(
        f"RESULT: RED. {len(findings)} finding(s). Per rule: {dict(sorted(by_rule.items()))}. The matched text is not printed. {guard.TRIPWIRE}"
    )


def check_age(hours):
    """-> the limit to apply in seconds, or None for the guard's own. Refuses a limit that is not a positive finite number."""
    if hours is None:
        return None
    if not isinstance(hours, (int, float)) or isinstance(hours, bool) or not math.isfinite(hours) or hours <= 0:
        raise Refusal("bad-input", "--max-terms-age-hours must be a positive, finite number")
    return int(hours * 3600)


def pr_text_sha256(title, body):
    """-> the lower-case hex sha256 over the UTF-8 bytes of the PR title exactly as the API returns it, one LF (0x0A), then the PR body exactly as the API returns it. A null body counts
    as the empty string. There is no trimming, no newline normalisation and no Unicode normalisation. The one definition of the digest: a consumer imports or mirrors it, so that its
    own re-read of the title and body can equal the digest of this run. Refuses (TypeError) a title that is not text and a body that is neither text nor null; a lone surrogate in either raises UnicodeEncodeError (the text has no UTF-8 bytes)."""
    if not isinstance(title, str) or not (body is None or isinstance(body, str)):
        raise TypeError("the title must be text and the body text or null")
    return hashlib.sha256(title.encode("utf-8") + b"\n" + (body or "").encode("utf-8")).hexdigest()


DIGEST_KEY = "pr_text_sha256"
DIGEST_HEX = re.compile(r"[0-9a-f]{64}")


def write_digest_output(env, pr):
    """Append `pr_text_sha256=<hex>` (one line, nothing else) to the file the workflow's output variable names, computed by pr_text_sha256 over exactly the title and body the scan used (`pr`, the
    first read). Nothing is written when the variable is unset or empty. A title or body that cannot be hashed, a digest that is not 64 hex, or a file that cannot be written refuses (the
    line is then not appended: it is built whole first and written in one call). Called only on a green run, after the pull request was read in full and scanned."""
    target = env.get("GITHUB_OUTPUT")
    if not target:
        return
    try:
        digest = pr_text_sha256(pr["title"], pr["body"])
    except (TypeError, UnicodeEncodeError):
        raise Refusal("pr-text-unhashable", "the pull request's title or body cannot be hashed (not text, or no UTF-8 bytes)") from None
    if not DIGEST_HEX.fullmatch(digest):
        raise Refusal("pr-text-unhashable", "the digest is not 64 lower-case hex digits")
    try:
        with open(target, "a", encoding="utf-8") as out:
            out.write(f"{DIGEST_KEY}={digest}\n")
    except OSError:
        raise Refusal("output-unwritable", "the workflow's output file cannot be written") from None


def shown_hours(seconds):
    hours = seconds / 3600
    return str(int(hours)) if hours == int(hours) else f"{hours:g}"


def clear_guard_env():
    """The guard reads os.environ itself (not the dict a run was given): clear its variables there, spelled out one by one."""
    os.environ.pop("FACTLATTICE_DISCLOSURE_RULES", None)
    os.environ.pop("FACTLATTICE_PUBLISH_VOCAB", None)
    os.environ.pop("FACTLATTICE_NEUTRALITY_TERMS", None)
    os.environ.pop("FACTLATTICE_NEUTRALITY_CONTEXTS", None)


class Mode:
    """Whether the mode line has been printed yet: a refusal prints it (as REFUSED) only if the run had not already printed the REQUIRED form."""

    printed = False
    context_unsafe = frozenset()  # the ids whose contexts hold a positive lookaround, set when the overlay's rules are loaded


def refuse(r, mode, who="leak-check", subject="pull request"):
    """-> 1, after printing the refusal (the mode line first, when not yet printed). The message never holds a term or the text of what was read. `who` and `subject` name
    the workflow and the thing it read, for a second workflow that uses this machinery."""
    if not mode.printed:
        print(LINE_REFUSED.format(cause=r.cause))
    print(f"⛔ {who} refused: {r} ({r.cause}). The check FAILS; nothing was cleared. The text of the {subject} is not printed.")
    print(f"::error::{who} refused ({r.cause})")
    return 1


def planted_control_failures(guard, rules):
    """-> the guard's control failures: every rule fires on its own control, the legitimate lines stay clean, and tree mode finds a planted control. The run's planted control is never suppressed:
    this takes no mask, and ALLOWED_TERMS has no part in it."""
    return guard._control_failures(rules, echo=None, reveal=False)


def load_overlay_rules(guard, overlay_repo, secret, base_url, base_root, age_seconds, mode, held_digests=HELD_SET_DIGESTS):
    """Read the overlay with the one read-only token, load every rule, run the guard's controls and print the mode line (then `mode.printed` is set). -> (base rules, loaded
    neutrality terms, the states of the sets: the vocabulary's, the denylist's, then the others). Used by every workflow that applies the overlay's rules; refuses on anything the publication gate refuses."""
    if age_seconds is not None:
        guard.NEUTRALITY_MAX_AGE_SECONDS = (
            age_seconds  # this run's own copy of the guard: the guard's 6 h default is unchanged for local use
        )
    with tempfile.TemporaryDirectory(prefix="lc-overlay-") as tmp:
        os.chmod(tmp, 0o700)
        files = fetch_overlay(gh_api.Api(overlay_repo, token=secret, base=base_url), tmp, held_digests)
        base, nload, states = load_rules(guard, files, base_root)
        if files["contexts"]:
            contexts, _problem, _sha = guard.load_neutrality_contexts(files["contexts"])  # already loaded once by load_rules, which refused an unusable table
            mode.context_unsafe = context_unsafe_ids(contexts)
        failures = planted_control_failures(guard, base + nload.rules)
        if failures:
            raise Refusal("controls-failed", "; ".join(f"control: {x}" for x in failures))
        print(
            LINE_REQUIRED.format(sha=nload.terms.sha256, at=nload.terms.generated_at)
            + LINE_AGE.format(hours=shown_hours(guard.NEUTRALITY_MAX_AGE_SECONDS))
            + LINE_OVERLAY.format(commit=files["commit"], sets=", ".join(files["shown"][r] for r in sorted(files["rules"]) + [TERMS_SET] + ([CONTEXTS_SET] if files["contexts"] else [])))
        )
        mode.printed = True
        print(guard.exempt_note(nload))
        print(guard.corpus_exempt_note(nload))
    return base, nload, states


def run(env, base_root, max_terms_age_hours=None):
    """-> exit code. Prints the mode line first, always."""
    mode = Mode()
    try:
        clear_guard_env()
        age_seconds = check_age(max_terms_age_hours)
        repo, number, event_head, overlay_repo, token, secret = read_inputs(env)
        entries = parse_allowed_terms(env)
        guard = load_guard(base_root)
        base_url = env.get("GITHUB_API_URL") or gh_api.API
        base, nload, states = load_overlay_rules(guard, overlay_repo, secret, base_url, base_root, age_seconds, mode)
        rules = base + nload.rules
        lint_allowed_terms(guard, rules, entries, mode.context_unsafe)
        allow = AllowedMask(entries, mode.context_unsafe)
        api = gh_api.Api(repo, token=token, base=base_url)
        pr = collect_pr(api, number, event_head)
        head_api = api if pr["head_repo"] == repo else gh_api.Api(pr["head_repo"], token=token, base=base_url)
        findings, scanned = scan_pr(guard, base, nload, head_api, pr, allow)
    except Refusal as r:
        return refuse(r, mode)
    except SystemExit as exc:  # gh_api's loud stops (no token, a network failure): the message is the client's, never PR text
        return refuse(Refusal("api-failure", str(exc)[:200]), mode)
    unscannable = sum(1 for f in findings if f[3] == "unscannable-file")
    print(scope_line(pr, scanned, unscannable, states, nload, len(rules)))
    if entries:
        print(f"leak-check allowed-terms: entries={len(entries)} suppressed={sum(allow.counts.values())} per family: {dict(sorted(allow.counts.items()))}; the words are not printed")
    if entries and (allow.checks.reached or allow.lines_over):
        print(
            f"leak-check allowed-terms bound: compiled-checks={len(allow.checks.compiled)} of {MAX_COMPILED_CHECKS}, "
            f"lines-over-{MAX_CANDIDATES_PER_LINE}-candidates={allow.lines_over}; the affected findings stay red"
        )
    if findings:
        report(guard, findings)
        print(f"::error::leak-check: {len(findings)} finding(s); see the rule names above")
        return 1
    try:
        write_digest_output(env, pr)  # only here: the pull request was read in full and scanned with no finding
    except Refusal as r:
        return refuse(r, mode)
    print(
        "RESULT: green. No rule of the named vocabulary matched in the title, body, head branch name, commit messages and identities or changed files. This is a lexical tripwire over the named vocabulary: a name nobody added passes untouched."
    )
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--base-root",
        default=os.getcwd(),
        help="the base checkout (default: the current directory); tools/disclosure_guard.py is read from it",
    )
    ap.add_argument(
        "--max-terms-age-hours",
        type=float,
        default=None,
        help="the oldest the neutrality terms may be, in hours (default: the guard's own limit, 6 h); the mode line prints the limit applied",
    )
    args = ap.parse_args(argv)
    return run(os.environ, args.base_root, args.max_terms_age_hours)


if __name__ == "__main__":
    sys.exit(main())
