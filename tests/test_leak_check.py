"""The required leak check over a pull request's content (scripts/leak_check.py, run by the shared workflow shared-leak-check.yml, which the public caller leak-check.yml calls).

Every term and every rule here is SYNTHETIC (`quillworks`, `marblefoundry`, `zorpbot`, `frumpkin-lib`): nothing real is read, and a planted "leak" is a made-up
string. The GitHub API is a FAKE, a stub HTTP server on 127.0.0.1 that this file starts; nothing here contacts GitHub. The script runs as a subprocess, the way the
workflow runs it (cwd = a base checkout holding the guard and the staged scripts, environment as the workflow sets it, the event as a JSON file), so what is
measured is the same command line. A payload planted in a title only ever writes a marker file; it never runs git or touches the network.

What each group shows, and what the green of each cannot show:
  * a planted leak in a file, the title, the body and a commit message is refused, naming the rule and never the term (RED, exit 1);
  * a clean PR passes, with the mode line REQUIRED and a fresh sha first;
  * a missing secret, an overlay the token cannot read, an absent / stale / unparsable / future-dated / partial terms file, an absent or empty vocabulary or denylist FAIL
    CLOSED, each with a mode line `REQUIRED, REFUSED (<cause>)` and no PR read at all;
  * shell text in the title is handled as text: the marker a payload would write is absent afterwards, and the same title with a planted term is still refused.
Each of these fails when the check is made mute: see `test_a_check_that_cannot_see_is_red_on_every_planted_leak` (a run with the rules emptied is not a pass).
"""

import base64
import datetime
import hashlib
import http.server
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading

import pytest
import yaml

from tests._snapshot import is_published_snapshot, skip_reason

ROOT = pathlib.Path(__file__).resolve().parents[1]
PUBLIC_DIR = (
    ROOT / "publish" / "github" / "workflows" if (ROOT / "publish" / "github" / "workflows").is_dir() else ROOT / ".github" / "workflows"
)
# the mutation table (tests/test_leak_check_mutations.py) points this at a mutated copy of the scripts and runs this file against it
SCRIPTS = pathlib.Path(os.environ.get("LEAK_CHECK_SCRIPTS_DIR") or PUBLIC_DIR / "scripts")
# ... and this at a folder holding a mutated copy of the two workflow files (leak-check.yml, shared-leak-check.yml)
WORKFLOWS = pathlib.Path(os.environ.get("LEAK_CHECK_WORKFLOWS_DIR") or PUBLIC_DIR)
LC_FILE, SHARED_FILE = "leak-check.yml", "shared-leak-check.yml"
GUARD = ROOT / "tools" / "disclosure_guard.py"
T = "\t"
RUN_LINE = "python3 .github/workflows/scripts/leak_check.py --max-terms-age-hours 192"  # the one run line of both leak-check workflow files, pinned exactly: 999999 or no option is red
REPO, OVERLAY = "owner/pub", "owner/overlay"
BASE_TOKEN, SECRET = "base-read-token", "overlay-read-token"
VOCAB_TERM, DENY_TERM, AGENT, CORPUS = "quillworks", "marblefoundry", "zorpbot", "frumpkin-lib"
VOCAB = T.join([VOCAB_TERM, f"built by {VOCAB_TERM} inc", "a vendor name", "vocab-vendor"]) + "\n"
DENY = T.join([DENY_TERM, f"a {DENY_TERM} order", "a synthetic customer", "deny-customer"]) + "\n"
TERMS_PATH = "private/neutrality-terms.json"
# every set of the fake's default overlay, as the first line names them: the .tsv files sorted, then the terms file, then the contexts file when there is one
DEFAULT_SETS = ("private/disclosure-denylist.tsv", "private/publish-vocabulary.tsv", "private/neutrality-terms.json")
SHA1 = "1" * 40
OVERLAY_SHA = "ab12cd34ef" * 4  # the overlay commit the fake serves as its default branch's head
EXTRA_TERM = "snarflewick"  # a term of a sixth, synthetic rules set
EXTRA_SET = "private/zorpvocab.tsv"
NAME_TERM = "glarbnik"  # an invented private word, used below as the stem of an overlay file name
CONTEXTS_PATH = "private/neutrality-term-contexts.json"
EXTRA_ROW = T.join([EXTRA_TERM, f"made by {EXTRA_TERM} co", "a synthetic extra set", "extra-set-rule"]) + "\n"
SHA2 = "2" * 40
NOW = datetime.datetime.now(datetime.UTC).replace(microsecond=0)


def stamp(offset_s=0):
    return (NOW + datetime.timedelta(seconds=offset_s)).strftime("%Y-%m-%dT%H:%M:%SZ")


def terms_doc(generated_at=None, hand=None, sha=None, agents=None, corpora=None):
    agents, corpora = sorted(agents or [AGENT]), sorted(corpora or [CORPUS])
    digest = hashlib.sha256(
        json.dumps({"agent_ids": agents, "corpus_ids": corpora}, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {
        "_header": {
            "generated_at": stamp(-60) if generated_at is None else generated_at,
            "generator": "x",
            "sources": {"hand_additions": {"agent_ids": 1, "corpus_ids": 1} if hand is None else hand},
            "sha256": digest if sha is None else sha,
        },
        "agent_ids": agents,
        "corpus_ids": corpora,
    }


# ---------------------------------------------------------------------------------------------------------------------------------- the fake API
class Fake:
    """An in-memory model of the GitHub API's read routes this script uses. `calls` records (method, path, token) for every request."""

    def __init__(self):
        self.calls = []
        self.pr = {
            "title": "a clean title",
            "body": "a clean body",
            "commits": [("a" * 40, "a clean message")],
            "files": {"src/a.py": "x = 1\n"},
            "head_repo": REPO,
            "branch": "feature/clean",
            "author": ("A Person", "a@example.test"),
            "committer": ("B Person", "b@example.test"),
            "head_sha": SHA1,
        }
        self.overlay = {
            "private/publish-vocabulary.tsv": VOCAB.encode(),
            "private/disclosure-denylist.tsv": DENY.encode(),
            TERMS_PATH: json.dumps(terms_doc()).encode(),
        }
        self.overlay_status = {}  # path -> forced status
        self.overlay_branch = "trunk"  # the overlay repository's default branch
        self.overlay_sha = OVERLAY_SHA  # the head of that branch
        self.overlay_head_moves = False  # a push lands on the overlay right after the head is first read
        self.overlay_extra_entries = {}  # name -> type of an entry of private/ that is not a plain file of self.overlay
        self.overlay_refs = []  # (path, ref) of every contents read
        self.changed_files_override = None
        self.commits_override = None
        self.removed = set()
        self.unreadable_blobs = set()
        self.null_commits = False
        self.move_head_after_files = False
        self.title_after_first_read = None  # a title edit that lands right after the first read of the pull request
        self.pr_reads = 0

    def blob_sha(self, path):
        return hashlib.sha1(path.encode()).hexdigest()

    def pr_json(self):
        pr = self.pr
        return {
            "title": pr["title"],
            "body": pr["body"],
            "head": {"sha": pr["head_sha"], "ref": pr["branch"], "repo": {"full_name": pr["head_repo"]} if pr["head_repo"] else None},
            "commits": len(pr["commits"]) if self.commits_override is None else self.commits_override,
            "changed_files": len(pr["files"]) if self.changed_files_override is None else self.changed_files_override,
        }

    def overlay_route(self, path, query, token):
        """-> the answer of the overlay's routes (its repository, its default branch's head, its contents), or None for a path that is not one of them."""
        if path in (f"/repos/{OVERLAY}", f"/repos/{OVERLAY}/commits/{self.overlay_branch}"):
            if token != SECRET:
                return 401, b'{"message":"Bad credentials"}', "application/json"
            if path == f"/repos/{OVERLAY}":
                return 200, json.dumps({"default_branch": self.overlay_branch}).encode(), "application/json"
            head = self.overlay_sha
            if self.overlay_head_moves:
                self.overlay_sha = "ee" * 20
            return 200, json.dumps({"sha": head}).encode(), "application/json"
        m = re.fullmatch(rf"/repos/({re.escape(OVERLAY)})/contents/(.+)", path)
        if not m:
            return None
        if token != SECRET:
            return 401, b'{"message":"Bad credentials"}', "application/json"
        rel = m.group(2)
        self.overlay_refs.append((rel, (query.get("ref") or [""])[0]))
        if rel in self.overlay_status:
            return self.overlay_status[rel], b'{"message":"x"}', "application/json"
        if rel == "private":  # the folder's listing
            names = {k.split("/", 1)[1]: "file" for k in self.overlay if k.startswith("private/") and "/" not in k[8:]}
            names.update(self.overlay_extra_entries)
            return 200, json.dumps([{"name": n, "path": f"private/{n}", "type": t} for n, t in sorted(names.items())]).encode(), "application/json"
        if rel not in self.overlay:
            return 404, b'{"message":"Not Found"}', "application/json"
        return 200, self.overlay[rel], "application/vnd.github.raw"

    def route(self, method, path, query, token):
        self.calls.append((method, path, token))
        answer = self.overlay_route(path, query, token)
        if answer:
            return answer
        if token != BASE_TOKEN:
            return 401, b'{"message":"Bad credentials"}', "application/json"
        if path == f"/repos/{REPO}/pulls/7":
            answer = json.dumps(self.pr_json()).encode()
            self.pr_reads += 1
            if self.pr_reads == 1 and self.title_after_first_read is not None:
                self.pr["title"] = self.title_after_first_read
            return 200, answer, "application/json"
        page = int((query.get("page") or ["1"])[0])
        if path == f"/repos/{REPO}/pulls/7/commits" and self.null_commits:
            return 200, b"null", "application/json"
        if path == f"/repos/{REPO}/pulls/7/commits":

            def who(t):
                return {"name": t[0], "email": t[1], "date": "2026-01-01T00:00:00Z"}

            items = [
                {"sha": s, "commit": {"message": m_, "author": who(self.pr["author"]), "committer": who(self.pr["committer"])}}
                for s, m_ in self.pr["commits"]
            ]
            return 200, json.dumps(items[(page - 1) * 100 : page * 100]).encode(), "application/json"
        if path == f"/repos/{REPO}/pulls/7/files":
            items = [
                # no `size` here: GitHub's pull-request files answer carries none
                {"filename": f, "status": "removed" if f in self.removed else "added", "sha": self.blob_sha(f)}
                for f in self.pr["files"]
            ]
            if self.move_head_after_files:
                self.pr["head_sha"] = SHA2  # a push lands while the lists are being read
            return 200, json.dumps(items[(page - 1) * 100 : page * 100]).encode(), "application/json"
        b = re.fullmatch(rf"/repos/{re.escape(self.pr['head_repo'] or 'none/none')}/git/blobs/([0-9a-f]{{40}})", path)
        if b:
            for f, c in self.pr["files"].items():
                if self.blob_sha(f) == b.group(1) and f not in self.unreadable_blobs:
                    raw = c if isinstance(c, bytes) else c.encode()
                    body = {"encoding": "base64", "content": base64.b64encode(raw).decode(), "size": len(raw)}
                    return 200, json.dumps(body).encode(), "application/json"
        return 404, b'{"message":"Not Found"}', "application/json"


@pytest.fixture
def server():
    fake = Fake()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            from urllib.parse import parse_qs, urlsplit

            u = urlsplit(self.path)
            token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
            status, body, ctype = fake.route("GET", u.path, parse_qs(u.query), token)
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):  # any write is recorded and refused: this check only reads
            fake.calls.append(("POST", self.path, ""))
            self.send_response(405)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_PUT = do_PATCH = do_DELETE = do_POST

        def log_message(self, *a):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    fake.url = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield fake
    httpd.shutdown()
    httpd.server_close()


# ---------------------------------------------------------------------------------------------------------------------------------- running the script
def held_digest(path):
    return hashlib.sha256(path.encode()).hexdigest()


HELD_A, HELD_B = "private/zorpheld.tsv", "private/zorpheld-two.tsv"  # invented names of two sets whose required status is held by digest


def stage_script(dest, held):
    """Copy leak_check.py to `dest` with its tuple of digest-held required sets replaced by `held` (digests). A test that needs the script's own tuple copies it unchanged."""
    src = (SCRIPTS / "leak_check.py").read_text(encoding="utf-8")
    patched, n = re.subn(r"^HELD_SET_DIGESTS = .*$", f"HELD_SET_DIGESTS = {tuple(held)!r}", src, count=1, flags=re.M)
    assert n == 1, "the script has no one-line HELD_SET_DIGESTS assignment"
    dest.write_text(patched, encoding="utf-8")


def make_base(tmp_path, agents=(), guard=GUARD, held=()):
    """A base checkout as the workflow sees it: the guard, the staged scripts and (optionally) agents/<stem>.md files. Nothing of the PR is in it. `held` is the digest list the staged
    script uses for its digest-held required sets (none by default: the fake overlay holds only invented files); held=None stages the script as shipped."""
    base = tmp_path / "base"
    (base / "tools").mkdir(parents=True, exist_ok=True)
    shutil.copy(guard, base / "tools" / "disclosure_guard.py")
    (base / ".github" / "workflows" / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy(SCRIPTS / "gh_api.py", base / ".github" / "workflows" / "scripts" / "gh_api.py")
    if held is None:
        shutil.copy(SCRIPTS / "leak_check.py", base / ".github" / "workflows" / "scripts" / "leak_check.py")
    else:
        stage_script(base / ".github" / "workflows" / "scripts" / "leak_check.py", held)
    if agents:
        (base / "agents").mkdir(exist_ok=True)
        for a in agents:
            (base / "agents" / f"{a}.md").write_text("# a shipped agent\n", encoding="utf-8")
    return base


def workflow_run_text(file=SHARED_FILE):
    wf = yaml.safe_load((WORKFLOWS / file).read_text(encoding="utf-8"))
    return next(s["run"] for s in wf["jobs"]["leak-check"]["steps"] if "run" in s)


def run_check(tmp_path, fake, secret=SECRET, extra_env=None, base=None, number=7, event=None, run_text=None, extra_args=""):
    """Run the workflow's own run text under bash in the base checkout, with the environment the workflow's `env:` gives it. -> CompletedProcess."""
    base = base or make_base(tmp_path)
    ev = tmp_path / "event.json"
    ev.write_text(
        json.dumps(
            event
            if event is not None
            else {"action": "opened", "pull_request": {"number": number, "title": "NOT READ FROM HERE", "head": {"sha": SHA1}}}
        ),
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path / "home"),
        "TMPDIR": os.environ.get("TMPDIR", str(tmp_path)),
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_EVENT_PATH": str(ev),
        "GITHUB_API_URL": fake.url,
        "GITHUB_TOKEN": BASE_TOKEN,
        "OVERLAY_READ_TOKEN": secret,
        "LC_OVERLAY_REPO": OVERLAY,
    }
    env.update(extra_env or {})
    return subprocess.run(
        ["bash", "-e", "-c", (run_text or workflow_run_text()) + extra_args], cwd=str(base), env=env, capture_output=True, text=True, timeout=120
    )


def listed(p):
    return [x.strip() for x in p.stdout.splitlines()]


def out(p):
    return p.stdout + p.stderr


def no_term(p):
    text = out(p).lower()
    for t in (VOCAB_TERM, DENY_TERM, AGENT, CORPUS, EXTRA_TERM, NAME_TERM):
        assert t.lower() not in text, f"a term is in the output: {t!r}"


MODE_RE = re.compile(
    r"^neutrality terms: REQUIRED, sha256 [0-9a-f]{64}, generated_at \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ, max age \d+ h, overlay commit [0-9a-f]{40}, sets: \S.*$"
)
MODE_PREFIX_RE = re.compile(r"^neutrality terms: REQUIRED, sha256 [0-9a-f]{64}, generated_at \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ, max age \d+ h")


# ---------------------------------------------------------------------------------------------------------------------------------- a planted leak is refused, naming the rule
PLANTS = {
    "file": (
        "deny-customer",
        lambda f: f.pr["files"].update({"docs/notes.md": f"line one\nan order for {DENY_TERM} here\n"}),
        "file docs/notes.md:2  [deny-customer]",
    ),
    "title": ("vocab-vendor", lambda f: f.pr.update(title=f"fix the {VOCAB_TERM} case"), "title  [vocab-vendor]"),
    "body": ("vocab-vendor", lambda f: f.pr.update(body=f"fine\nsecond line names {VOCAB_TERM}\n"), "body:2  [vocab-vendor]"),
    "commit": (
        "deny-customer",
        lambda f: f.pr.update(commits=[("a" * 40, "fine"), ("b" * 40, f"subject\n\nbody for {DENY_TERM}")]),
        "commit " + "b" * 12 + ":3  [deny-customer]",
    ),
    "generated agent id in the title": (
        "neutrality-agent-id",
        lambda f: f.pr.update(title=f"ask {AGENT} about it"),
        "title  [neutrality-agent-id]",
    ),
    "generated corpus id in a file": (
        "neutrality-corpus-id",
        lambda f: f.pr["files"].update({"x/y.txt": f"see {CORPUS} for more\n"}),
        "file x/y.txt:1  [neutrality-corpus-id]",
    ),
    "structural rule in a file": (
        "absolute-home-path",
        lambda f: f.pr["files"].update({"c.py": 'ROOT = "/Us' + 'ers/jdoe/checkout"\n'}),
        "file c.py:1  [absolute-home-path]",
    ),
}


@pytest.mark.parametrize("where", sorted(PLANTS))
def test_a_planted_leak_is_refused_naming_the_rule_and_never_the_term(tmp_path, server, where):
    rule, plant, line = PLANTS[where]
    plant(server)
    p = run_check(tmp_path, server)
    assert p.returncode == 1, out(p)
    lines = p.stdout.splitlines()
    assert MODE_RE.match(lines[0]), lines[0]
    assert line in listed(p), (line, lines)
    assert any(x.startswith("RESULT: RED. 1 finding(s). Per rule: {'%s': 1}." % rule) for x in lines), lines
    assert "jdoe" not in out(p)  # the matched span of a structural rule is not printed either
    no_term(p)
    print("RED leak-check:", where, "->", line)


def test_a_planted_path_is_masked_where_the_path_itself_is_the_hit(tmp_path, server):
    server.pr["files"].update({f"docs/{VOCAB_TERM}-notes.md": "clean content\n"})
    p = run_check(tmp_path, server)
    assert p.returncode == 1, out(p)
    assert "file docs/" + "*" * len(VOCAB_TERM) + "-notes.md:0  [vocab-vendor]" in listed(p), p.stdout
    no_term(p)


def test_a_file_name_cannot_inject_a_workflow_command_or_a_line(tmp_path, server):
    server.pr["files"].update({f"a::error::x\n::set-output name=y::z {DENY_TERM}.txt": "clean\n"})
    p = run_check(tmp_path, server)
    assert p.returncode == 1, out(p)
    printed = [x for x in p.stdout.splitlines() if x.startswith("  file ")]
    assert printed and all(re.fullmatch(r"  file [A-Za-z0-9._/*?-]+:\d+  \[[a-z-]+\]", x) for x in printed), printed
    assert not any(x.startswith("::set-output") or x.startswith("::error::x") for x in p.stdout.splitlines())


def test_every_leak_in_every_input_is_counted_and_listed_by_rule(tmp_path, server):
    for where in ("file", "title", "body", "commit"):
        PLANTS[where][1](server)
    p = run_check(tmp_path, server)
    assert p.returncode == 1
    result = next(x for x in p.stdout.splitlines() if x.startswith("RESULT: RED."))
    assert "4 finding(s)" in result and "'deny-customer': 2" in result and "'vocab-vendor': 2" in result, result
    no_term(p)


# ---------------------------------------------------------------------------------------------------------------------------------- a clean PR passes
def test_a_clean_pr_passes_with_the_required_mode_line_and_a_fresh_sha_first(tmp_path, server):
    p = run_check(tmp_path, server)
    assert p.returncode == 0, out(p)
    lines = p.stdout.splitlines()
    assert MODE_RE.match(lines[0]), lines[0]
    doc = terms_doc()
    assert (
        lines[0]
        == f"neutrality terms: REQUIRED, sha256 {doc['_header']['sha256']}, generated_at {json.loads(server.overlay[TERMS_PATH])['_header']['generated_at']}, max age 192 h, overlay commit {OVERLAY_SHA}, sets: {', '.join(DEFAULT_SETS)}"
    )
    assert any(
        x.startswith(
            "leak-check scope: files-changed=1 files-scanned=1 files-unscannable=0 commits=1 title=1 body=1 branch=1 commit-identities=2;"
        )
        for x in lines
    ), lines
    assert lines[-1].startswith("RESULT: green.") and "lexical tripwire" in lines[-1]
    no_term(p)


@pytest.mark.skipif(is_published_snapshot(), reason=skip_reason("tools/release_prep.py"))
def test_the_mode_line_is_release_preps_required_line_word_for_word(tmp_path, server):
    spec = importlib.util.spec_from_file_location("lc_mode_src", str(ROOT / "tools" / "release_prep.py"))
    src = pathlib.Path(spec.origin).read_text(encoding="utf-8")
    release = re.search(r'^LINE_REQUIRED = "([^"]+)"', src, re.M).group(1)
    ours = re.search(r'^LINE_REQUIRED = "([^"]+)"', (SCRIPTS / "leak_check.py").read_text(encoding="utf-8"), re.M).group(1)
    assert release == ours == "neutrality terms: REQUIRED, sha256 {sha}, generated_at {at}"
    refused = re.search(r'^LINE_REFUSED = "([^"]+)"', (SCRIPTS / "leak_check.py").read_text(encoding="utf-8"), re.M).group(1)
    assert refused == "neutrality terms: REQUIRED, REFUSED ({cause})"  # release_prep.mode_refusal_line's required form


def test_a_shipped_agent_name_is_not_a_leak_but_a_term_that_is_not_shipped_still_is(tmp_path, server):
    base = make_base(tmp_path, agents=[AGENT])
    server.pr["title"] = f"document {AGENT}'s definition"
    p = run_check(tmp_path, server, base=base)
    assert p.returncode == 0, out(p)
    assert "1 generated agent id(s) exempt as shipped product names" in p.stdout  # the guard's own line, by name
    server.pr["body"] = f"and {CORPUS} too"
    p = run_check(tmp_path, server, base=base)
    assert p.returncode == 1 and "body:1  [neutrality-corpus-id]" in listed(p), out(p)


def test_a_removed_file_is_not_read_and_a_pr_of_many_files_is_paged(tmp_path, server):
    server.pr["files"] = {f"d/f{i}.txt": "ok\n" for i in range(130)}
    server.removed = {"d/f3.txt"}
    p = run_check(tmp_path, server)
    assert p.returncode == 0, out(p)
    assert "files-changed=130 files-scanned=129" in p.stdout


# ---------------------------------------------------------------------------------------------------------------------------------- fail closed
def test_a_missing_secret_fails_closed_naming_the_secret_and_reads_nothing(tmp_path, server):
    for value in ("", "   "):
        p = run_check(tmp_path, server, secret=value)
        assert p.returncode == 1, out(p)
        lines = p.stdout.splitlines()
        assert lines[0] == "neutrality terms: REQUIRED, REFUSED (no-overlay-secret)", lines
        assert "OVERLAY_READ_TOKEN" in p.stdout and "check fails rather than pass without them" in p.stdout
        assert not any(x.startswith("RESULT: green") for x in lines)
        assert server.calls == [], server.calls  # not one request: no overlay read and no PR read
    print("RED missing secret:", p.stdout.splitlines()[0])


def test_the_secret_variable_absent_from_the_environment_is_the_same_failure(tmp_path, server):
    base = make_base(tmp_path)
    ev = tmp_path / "event.json"
    ev.write_text(json.dumps({"pull_request": {"number": 7, "head": {"sha": SHA1}}}))
    env = {
        "PATH": os.environ["PATH"],
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_EVENT_PATH": str(ev),
        "GITHUB_API_URL": server.url,
        "GITHUB_TOKEN": BASE_TOKEN,
    }
    p = subprocess.run(["bash", "-e", "-c", workflow_run_text()], cwd=str(base), env=env, capture_output=True, text=True, timeout=120)
    assert p.returncode == 1 and p.stdout.splitlines()[0] == "neutrality terms: REQUIRED, REFUSED (no-overlay-secret)", out(p)


def set_terms(server, doc):
    server.overlay[TERMS_PATH] = doc if isinstance(doc, bytes) else json.dumps(doc).encode()


CAUSES = {
    "terms file absent": (lambda s: s.overlay.pop(TERMS_PATH), "missing"),
    "terms file stale": (lambda s: set_terms(s, terms_doc(generated_at=stamp(-193 * 3600))), "stale"),
    "terms file future-dated": (lambda s: set_terms(s, terms_doc(generated_at=stamp(7200))), "future-dated"),
    "terms file unparsable": (lambda s: set_terms(s, b"{not json"), "unparsable"),
    "terms file not the shape": (lambda s: set_terms(s, {"agent_ids": []}), "shape"),
    "terms file sha256 does not match its lists": (lambda s: set_terms(s, terms_doc(sha="0" * 64)), "sha256-mismatch"),
    "terms file written without hand additions": (lambda s: set_terms(s, terms_doc(hand="NONE (file absent)")), "partial"),
    "vocabulary file absent": (lambda s: s.overlay.pop("private/publish-vocabulary.tsv"), "missing"),
    "denylist file absent": (lambda s: s.overlay.pop("private/disclosure-denylist.tsv"), "missing"),
    "vocabulary file empty": (lambda s: s.overlay.update({"private/publish-vocabulary.tsv": b"# only a comment\n"}), "rules-unusable"),
    "denylist row that misses its own control": (
        lambda s: s.overlay.update({"private/disclosure-denylist.tsv": T.join(["abc", "xyz", "why", "bad"]).encode() + b"\n"}),
        "rules-unusable",
    ),
    "vocabulary and denylist are the same content": (
        lambda s: s.overlay.update({"private/publish-vocabulary.tsv": DENY.encode()}),
        "rules-unusable",
    ),
    "the token is refused for the terms file": (lambda s: s.overlay_status.update({TERMS_PATH: 403}), "overlay-unreadable"),
    "the overlay answers 401 for every file": (
        lambda s: s.overlay_status.update(
            {k: 401 for k in ("private/publish-vocabulary.tsv", "private/disclosure-denylist.tsv", TERMS_PATH)}
        ),
        "overlay-unreadable",
    ),
    "a file that is not text": (lambda s: s.overlay.update({"private/disclosure-denylist.tsv": b"\xff\xfe\x00\x01"}), "overlay-unreadable"),
}


@pytest.mark.parametrize("what", sorted(CAUSES))
def test_an_unusable_overlay_fails_closed_with_its_cause_and_never_reads_the_pr(tmp_path, server, what):
    mutate, cause = CAUSES[what]
    mutate(server)
    server.pr["title"] = f"{VOCAB_TERM} planted, but the rules never loaded"
    p = run_check(tmp_path, server)
    assert p.returncode == 1, out(p)
    lines = p.stdout.splitlines()
    assert lines[0] == f"neutrality terms: REQUIRED, REFUSED ({cause})", lines
    assert not any(x.startswith("RESULT: green") for x in lines)
    assert not any("/pulls/" in c[1] for c in server.calls), server.calls
    no_term(p)
    print("RED fail closed:", what, "->", lines[0])


def test_a_stale_terms_file_is_refused_only_past_the_guards_own_limit(tmp_path, server):
    set_terms(server, terms_doc(generated_at=stamp(-191 * 3600)))  # inside the workflow's 192-hour limit
    p = run_check(tmp_path, server)
    assert p.returncode == 0, out(p)


def test_an_optional_contexts_table_that_is_absent_does_not_fail_and_one_that_is_present_is_used(tmp_path, server):
    p = run_check(tmp_path, server)
    assert p.returncode == 0 and "contexts" not in p.stdout.split("RESULT")[0].lower().replace("neutrality term contexts", "")
    server.overlay["private/neutrality-term-contexts.json"] = json.dumps({"zorp": [r"(?!(?<=\.)(?i:zorp_store)(?![A-Za-z0-9]))"]}).encode()
    p = run_check(tmp_path, server)
    assert p.returncode == 0, out(p)


@pytest.mark.parametrize(
    ("what", "mutate", "cause"),
    [
        ("more commits than the list returns", lambda s: setattr(s, "commits_override", 300), "commits-incomplete"),
        ("more files than the list returns", lambda s: setattr(s, "changed_files_override", 3001), "files-incomplete"),
        ("a head repository that is gone", lambda s: s.pr.update(head_repo=None), "pr-unreadable"),
    ],
)
def test_a_pr_that_cannot_be_read_in_full_fails_closed(tmp_path, server, what, mutate, cause):
    mutate(server)
    p = run_check(tmp_path, server)
    assert p.returncode == 1, out(p)
    assert MODE_RE.match(p.stdout.splitlines()[0])  # the rules loaded; the refusal is about the PR
    assert f"({cause})" in p.stdout and "RESULT: green" not in p.stdout, out(p)


def test_a_file_the_api_cannot_return_is_a_finding_not_a_pass(tmp_path, server):
    server.pr["files"]["gone.txt"] = "x\n"
    server.unreadable_blobs = {"gone.txt"}  # the listing names a blob the blob route will not return
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and "file gone.txt:0  [unscannable-file]" in listed(p), out(p)


@pytest.mark.parametrize(
    "event",
    [
        {},
        {"pull_request": {}},
        {"pull_request": {"number": "7"}},
        {"pull_request": {"number": 0}},
        {"pull_request": {"number": True}},
        {"pull_request": {"number": 7}},  # no head sha: the event cannot be compared with the API
        {"pull_request": {"number": 7, "head": {"sha": "xyz"}}},
    ],
)
def test_a_malformed_event_fails_closed(tmp_path, server, event):
    p = run_check(tmp_path, server, event=event)
    assert p.returncode == 1 and "(bad-input)" in p.stdout, out(p)
    assert server.calls == []


def test_the_guards_environment_variables_cannot_move_a_rule_file(tmp_path, server):
    """A runner's own FACTLATTICE_* variables must not point the guard at another rules file: the overlay's files are the only ones read."""
    other = tmp_path / "other.tsv"
    other.write_text(T.join(["anything", "anything", "x", "other-rule"]) + "\n")
    server.pr["title"] = "anything at all"
    extra = {
        "FACTLATTICE_DISCLOSURE_RULES": str(other),
        "FACTLATTICE_PUBLISH_VOCAB": str(other),
        "FACTLATTICE_NEUTRALITY_TERMS": str(other),
    }
    # the contexts table is the one input the guard reads from the environment when no path is passed: a runner variable naming a missing file must not refuse the run
    extra["FACTLATTICE_NEUTRALITY_CONTEXTS"] = str(tmp_path / "no-such-contexts.json")
    p = run_check(tmp_path, server, extra_env=extra)
    assert p.returncode == 0 and "other-rule" not in out(p), out(p)


# ---------------------------------------------------------------------------------------------------------------------------------- read as data
def test_the_check_only_reads_and_each_token_goes_only_where_it_belongs(tmp_path, server):
    PLANTS["title"][1](server)
    p = run_check(tmp_path, server)
    assert p.returncode == 1
    assert server.calls and {c[0] for c in server.calls} == {"GET"}
    overlay_calls = [c for c in server.calls if c[1] == f"/repos/{OVERLAY}" or f"/repos/{OVERLAY}/" in c[1]]
    pr_calls = [c for c in server.calls if f"/repos/{REPO}/" in c[1]]
    assert overlay_calls and pr_calls and len(overlay_calls) + len(pr_calls) == len(server.calls)
    assert {c[2] for c in overlay_calls} == {SECRET} and {c[2] for c in pr_calls} == {BASE_TOKEN}
    assert SECRET not in out(p) and BASE_TOKEN not in out(p)
    # the overlay was read through its repository, its default branch's head and its contents only
    assert {re.sub(r"/contents/.*", "/contents/<path>", c[1]) for c in overlay_calls} == {
        f"/repos/{OVERLAY}",
        f"/repos/{OVERLAY}/commits/trunk",
        f"/repos/{OVERLAY}/contents/<path>",
    }
    # the PR was read through the pull request, commits, files and blob routes only
    kinds = {re.sub(r"[0-9a-f]{40}", "<sha>", c[1]).replace("/7", "/<n>") for c in pr_calls}
    assert kinds == {
        f"/repos/{REPO}/pulls/<n>",
        f"/repos/{REPO}/pulls/<n>/commits",
        f"/repos/{REPO}/pulls/<n>/files",
        f"/repos/{REPO}/git/blobs/<sha>",
    }, kinds


def test_a_fork_heads_blobs_are_read_from_the_head_repository_with_the_base_token(tmp_path, server):
    server.pr["head_repo"] = "someone/pub"
    PLANTS["file"][1](server)
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and "file docs/notes.md:2  [deny-customer]" in listed(p), out(p)
    assert any(c[1].startswith("/repos/someone/pub/git/blobs/") and c[2] == BASE_TOKEN for c in server.calls)


# a title that is shell syntax. The payload writes a marker file ONLY; it never runs git and never touches the network.
PAYLOADS = ["$(touch MARKER)", '"; touch MARKER #', "`touch MARKER`", "'; touch MARKER; '", "${IFS}$(touch MARKER)", "x\\$(touch MARKER)"]


@pytest.mark.parametrize("payload", PAYLOADS)
def test_shell_text_in_the_title_body_and_commit_message_is_text_and_leaves_no_marker(tmp_path, server, payload):
    # The marker is a RELATIVE name: the check runs with its working directory in `base`, so a payload that ran would create it there. No absolute path is embedded in the
    # scanned text (a path under a home directory is itself a hit of the built-in absolute-home-path rule, which would make this test depend on where tmp_path sits).
    cmd = payload
    assert "/" not in cmd and "MARKER" in cmd
    markers = [tmp_path / "base" / "MARKER", tmp_path / "MARKER"]
    server.pr["title"] = cmd
    server.pr["body"] = cmd
    server.pr["commits"] = [("a" * 40, cmd)]
    server.pr["files"]["pay.txt"] = cmd + "\n"
    p = run_check(tmp_path, server)
    assert p.returncode == 0 and p.stdout.splitlines()[-1].startswith("RESULT: green."), out(p)  # clean text passes
    assert not any(m.exists() for m in markers)
    # the same text with a planted term is read (not skipped) and refused, still with no marker
    server.pr["title"] = f"{cmd} {VOCAB_TERM}"
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and "title  [vocab-vendor]" in listed(p), out(p)
    assert not any(m.exists() for m in markers)
    assert cmd not in out(p)
    print("no marker:", payload)


def test_the_workflow_never_puts_pr_text_in_the_environment_or_a_command():
    """The scan step is in the shared file (leak-check.yml only calls it); its env holds the token, the overlay name and the one input, and nothing of the event."""
    wf = yaml.safe_load((WORKFLOWS / SHARED_FILE).read_text(encoding="utf-8"))
    step = next(s for s in wf["jobs"]["leak-check"]["steps"] if "run" in s)
    assert step["run"] == RUN_LINE
    assert sorted(step["env"]) == ["ALLOWED_TERMS", "GITHUB_TOKEN", "LC_OVERLAY_REPO", "OVERLAY_READ_TOKEN"]
    assert not any("github.event" in str(v) for v in step["env"].values())


# ---------------------------------------------------------------------------------------------------------------------------------- the negative control
def test_a_check_that_cannot_see_is_red_on_every_planted_leak(tmp_path, server):
    """The control of the controls: a guard whose matcher never fires must not produce a pass. Here the guard copy in the base checkout has its predicate made mute; the
    script's own controls (every rule fires on its own control) refuse the run, so a check that sees nothing cannot report green."""
    base = make_base(tmp_path)
    g = base / "tools" / "disclosure_guard.py"
    text = g.read_text(encoding="utf-8")
    muted = text.replace("return [r for r in rules if r.rx.search(line)]", "return []")
    assert muted != text
    g.write_text(muted, encoding="utf-8")
    PLANTS["title"][1](server)
    p = run_check(tmp_path, server, base=base)
    assert p.returncode == 1 and "(controls-failed)" in p.stdout, out(p)
    assert not any(x.startswith("RESULT: green") for x in p.stdout.splitlines())
    print("RED muted matcher:", p.stdout.splitlines()[0])


# ---------------------------------------------------------------------------------------------------------------------------------- the fix round
def scripts_module(name):
    spec = importlib.util.spec_from_file_location(f"lc_test_{name}", str(SCRIPTS / f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(SCRIPTS))
    return mod


# --- a rule name must never print a term
def vocab_with(extra):
    return (VOCAB + extra).encode()


UNSAFE = {
    "a vocabulary row named after its own term": lambda s: s.overlay.update(
        {"private/publish-vocabulary.tsv": vocab_with(T.join(["zzterm", "a zzterm here", "x", "zzterm-rule"]) + "\n")}
    ),
    "a denylist row named after a term of the vocabulary": lambda s: s.overlay.update(
        {
            "private/disclosure-denylist.tsv": DENY.encode()
            + T.join(["otherthing", "an otherthing", "x", f"{VOCAB_TERM}-customer"]).encode()
            + b"\n"
        }
    ),
}


@pytest.mark.parametrize("what", sorted(UNSAFE))
def test_a_rule_whose_name_is_matched_by_a_loaded_rule_refuses_with_a_count_never_the_name(tmp_path, server, what):
    UNSAFE[what](server)
    server.pr["title"] = f"a title naming {VOCAB_TERM} and zzterm"
    p = run_check(tmp_path, server)
    assert p.returncode == 1, out(p)
    lines = p.stdout.splitlines()
    assert lines[0] == "neutrality terms: REQUIRED, REFUSED (rule-name-unsafe)", lines
    assert re.search(r"\b[1-9][0-9]* rule name\(s\) are matched by a loaded rule", p.stdout), p.stdout
    for leak in ("zzterm", f"{VOCAB_TERM}-customer", "neutrality-agent-id", "vocab-vendor", "deny-customer"):
        assert leak not in out(p), leak
    assert not any("/pulls/" in c[1] for c in server.calls)
    print("RED rule-name-unsafe:", what, "->", lines[0])


def test_a_row_refused_at_load_never_prints_its_name(tmp_path, server):
    server.overlay["private/disclosure-denylist.tsv"] = T.join(["abc", "xyz", "why", "leakyname"]).encode() + b"\n"
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and "(rules-unusable)" in p.stdout, out(p)
    assert "leakyname" not in out(p)


def test_a_green_run_has_rule_names_that_no_rule_matches(tmp_path, server):
    p = run_check(tmp_path, server)
    assert p.returncode == 0 and "rule-name-unsafe" not in out(p)


# --- binary, compressed and non-UTF-8 content never passes green
import gzip  # noqa: E402

TEXT_WITH_TERM = f"first line\nsecond line names {VOCAB_TERM}\n"
BINARIES = {
    "a gzip file holding a term": (gzip.compress(f"order for {DENY_TERM}\n".encode()), "unscannable-file", 0),
    "a zip archive": (b"PK\x03\x04" + b"\x00" * 40, "unscannable-file", 0),
    "a bzip2 file": (b"BZh9" + b"1AY&SY" + b"\x00" * 20, "unscannable-file", 0),
    "an xz file": (b"\xfd7zXZ\x00" + b"\x00" * 20, "unscannable-file", 0),
    "a zstd file": (b"\x28\xb5\x2f\xfd" + b"\x00" * 20, "unscannable-file", 0),
    "a 7z archive": (b"7z\xbc\xaf\x27\x1c" + b"\x00" * 20, "unscannable-file", 0),
    "a png-like binary": (b"\x89PNG\r\n\x1a\n" + bytes(range(128, 200)), "unscannable-file", 0),
    "latin-1 text (not UTF-8)": (b"caf\xe9 " + VOCAB_TERM.encode() + b"\n", "unscannable-file", 0),
    "UTF-16 with NULs and no byte order mark": (TEXT_WITH_TERM.encode("utf-16-le"), "unscannable-file", 0),
    "text with a NUL byte": (b"clean\x00text\n", "unscannable-file", 0),
    "UTF-16 (little endian, with a mark) holding a term": (TEXT_WITH_TERM.encode("utf-16"), "vocab-vendor", 2),
    "UTF-16 (big endian, with a mark) holding a term": (b"\xfe\xff" + TEXT_WITH_TERM.encode("utf-16-be"), "vocab-vendor", 2),
    "UTF-32 (with a mark) holding a term": (TEXT_WITH_TERM.encode("utf-32"), "vocab-vendor", 2),
    "UTF-8 with a mark holding a term on its first line": (b"\xef\xbb\xbf" + f"{VOCAB_TERM} first\n".encode(), "vocab-vendor", 1),
    "UTF-16 with a mark that is cut in the middle of a character": (b"\xff\xfe" + b"a\x00b", "unscannable-file", 0),
}


@pytest.mark.parametrize("what", sorted(BINARIES))
def test_binary_compressed_and_non_utf8_content_is_never_green(tmp_path, server, what):
    data, rule, line = BINARIES[what]
    server.pr["files"] = {"assets/data.bin": data}
    p = run_check(tmp_path, server)
    assert p.returncode == 1, out(p)
    assert f"file assets/data.bin:{line}  [{rule}]" in listed(p), listed(p)
    assert "RESULT: green" not in p.stdout
    no_term(p)
    print("RED not green:", what, "->", f"{rule}:{line}")


def test_clean_utf8_with_a_mark_and_clean_utf16_pass_and_the_scope_line_counts_what_it_could_not_read(tmp_path, server):
    server.pr["files"] = {"a.txt": b"\xef\xbb\xbfclean\n", "b.txt": "clean\n".encode("utf-16"), "c.txt": b"", "d.txt": "café clean\n"}
    p = run_check(tmp_path, server)
    assert p.returncode == 0, out(p)
    assert "files-changed=4 files-scanned=4 files-unscannable=0" in p.stdout
    server.pr["files"]["e.bin"] = gzip.compress(b"x")
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and "files-changed=5 files-scanned=5 files-unscannable=1" in p.stdout, out(p)


def test_a_masked_path_names_the_unscannable_file(tmp_path, server):
    server.pr["files"] = {f"docs/{VOCAB_TERM}.gz": gzip.compress(b"x")}
    p = run_check(tmp_path, server)
    assert "file docs/" + "*" * len(VOCAB_TERM) + ".gz:0  [unscannable-file]" in listed(p) and "[vocab-vendor]" in p.stdout, out(p)
    no_term(p)


# --- the branch name and each commit's author and committer
def test_the_head_branch_name_is_scanned(tmp_path, server):
    server.pr["branch"] = f"fix/{VOCAB_TERM}-export"
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and "branch  [vocab-vendor]" in listed(p), out(p)
    no_term(p)


IDENTITIES = {
    "author name": (
        lambda s: s.pr.update(author=(f"{DENY_TERM} Person", "a@example.test")),
        "commit " + "a" * 12 + " author  [deny-customer]",
    ),
    "author email": (
        lambda s: s.pr.update(author=("A Person", f"a@{DENY_TERM}.example")),
        "commit " + "a" * 12 + " author  [deny-customer]",
    ),
    "committer name": (
        lambda s: s.pr.update(committer=(f"{VOCAB_TERM} Person", "b@example.test")),
        "commit " + "a" * 12 + " committer  [vocab-vendor]",
    ),
    "committer email": (
        lambda s: s.pr.update(committer=("B Person", f"b@{VOCAB_TERM}.example")),
        "commit " + "a" * 12 + " committer  [vocab-vendor]",
    ),
}


@pytest.mark.parametrize("what", sorted(IDENTITIES))
def test_each_commits_author_and_committer_name_and_email_are_scanned(tmp_path, server, what):
    plant, line = IDENTITIES[what]
    plant(server)
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and line in listed(p), out(p)
    no_term(p)
    print("RED identity:", what, "->", line)


# --- the head the event names is the head the API reports
def test_a_head_that_moved_since_the_event_fails_closed(tmp_path, server):
    server.pr["head_sha"] = SHA2
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and "(head-moved)" in p.stdout and "RESULT: green" not in p.stdout, out(p)
    assert not any(c[1].endswith("/commits") or "/files" in c[1] for c in server.calls), server.calls  # nothing of the moved head was read


# --- limits fail closed, with the shapes GitHub really sends
def test_a_blob_longer_than_the_limit_is_unscannable_over_the_real_wire_shape(tmp_path, server):
    mod = scripts_module("leak_check")
    server.pr["files"] = {"big.txt": b"a" * (mod.MAX_BLOB_BYTES + 10)}
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and "file big.txt:0  [unscannable-file]" in listed(p), out(p)


def test_the_length_limit_in_process_with_a_small_limit_and_a_blob_that_has_no_size(tmp_path):
    mod = scripts_module("leak_check")
    guard = mod.load_guard(ROOT)
    mod.MAX_BLOB_BYTES = 10

    class Api:
        def get(self, path, **kw):
            return 200, {"encoding": "base64", "content": base64.b64encode(b"x" * 11).decode()}  # no `size` field

    nload = type("N", (), {"rules": []})()
    pr = {"title": "", "body": "", "branch": "b", "commits": [], "files": [("a.txt", "added", "1" * 40)]}
    found, scanned = mod.scan_pr(guard, list(guard.BUILTIN_RULES), nload, Api(), pr)
    assert found == [("file", "a.txt", 0, "unscannable-file")] and scanned == 1


@pytest.mark.parametrize("which", ["commits", "count"])
def test_a_null_or_odd_page_refuses_cleanly_without_a_traceback(tmp_path, server, which):
    if which == "commits":
        server.null_commits = True
    else:
        server.changed_files_override = "many"  # a non-integer count from the API
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and "Traceback" not in out(p), out(p)
    assert "leak-check refused" in p.stdout and "::error::leak-check refused" in p.stdout, out(p)


# --- the token does not follow a redirect to another host
def test_the_token_is_not_sent_to_another_host_on_a_redirect_and_is_kept_on_the_same_host():
    seen = {"b": [], "a": []}

    class B(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen["b"].append(self.headers.get("Authorization"))
            body = b'{"where": "b"}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    hb = http.server.ThreadingHTTPServer(("127.0.0.1", 0), B)
    port_b = hb.server_address[1]

    class A(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen["a"].append(self.headers.get("Authorization"))
            if self.path.startswith("/repos/o/r/hop"):
                self.send_response(302)
                self.send_header("Location", f"http://localhost:{port_b}/elsewhere")
            elif self.path.startswith("/repos/o/r/same"):
                self.send_response(302)
                self.send_header("Location", "/repos/o/r/landing")
            else:
                body = b'{"where": "a"}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    ha = http.server.ThreadingHTTPServer(("127.0.0.1", 0), A)
    for h in (ha, hb):
        threading.Thread(target=h.serve_forever, daemon=True).start()
    try:
        gh_api = scripts_module("gh_api")
        api = gh_api.Api("o/r", token="tok", base=f"http://127.0.0.1:{ha.server_address[1]}")
        status, d = api.get("/hop")
        assert status == 200 and d == {"where": "b"} and seen["b"] == [None], seen  # the other host got no Authorization
        status, d = api.get("/same")
        assert status == 200 and d == {"where": "a"}
        assert seen["a"][-1] == "Bearer tok", seen  # the same host keeps it
    finally:
        for h in (ha, hb):
            h.shutdown()
            h.server_close()


# --- the age limit of the terms
def at_age(hours):
    return terms_doc(generated_at=stamp(-int(hours * 3600)))


def test_the_workflow_passes_192_hours_and_191_passes_193_refuses_and_the_mode_line_prints_the_limit(tmp_path, server):
    set_terms(server, at_age(191))
    p = run_check(tmp_path, server)
    assert p.returncode == 0 and MODE_RE.match(p.stdout.splitlines()[0]) and ", max age 192 h, overlay commit " in p.stdout.splitlines()[0], out(p)
    set_terms(server, at_age(193))
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and p.stdout.splitlines()[0] == "neutrality terms: REQUIRED, REFUSED (stale)", out(p)
    assert "the limit is 691200 s" in p.stdout
    print("RED stale at 193 h:", p.stdout.splitlines()[0])


def test_without_the_flag_the_guards_own_six_hour_limit_applies_and_the_line_says_so(tmp_path, server):
    bare = "python3 .github/workflows/scripts/leak_check.py"
    set_terms(server, at_age(5))
    p = run_check(tmp_path, server, run_text=bare)
    assert p.returncode == 0 and MODE_RE.match(p.stdout.splitlines()[0]) and ", max age 6 h, overlay commit " in p.stdout.splitlines()[0], out(p)
    set_terms(server, at_age(7))
    p = run_check(tmp_path, server, run_text=bare)
    assert p.returncode == 1 and "(stale)" in p.stdout.splitlines()[0]


@pytest.mark.parametrize("value", ["0", "-3", "nan", "inf"])
def test_an_age_limit_that_is_not_a_positive_finite_number_refuses(tmp_path, server, value):
    p = run_check(tmp_path, server, run_text=f"python3 .github/workflows/scripts/leak_check.py --max-terms-age-hours={value}")
    assert p.returncode == 1 and "(bad-input)" in p.stdout and server.calls == [], out(p)


# ---------------------------------------------------------------------------------------------------------------------------------- round three
@pytest.mark.parametrize("word", ["home", "agent", "path", "linux"])
def test_a_generated_id_equal_to_a_word_of_a_fixed_rule_name_does_not_refuse_the_run(tmp_path, server, word):
    """The names of the built-in and generated rules are fixed text of the base code; only overlay row names are checked."""
    set_terms(server, terms_doc(agents=[word], corpora=[CORPUS]))
    p = run_check(tmp_path, server)
    assert p.returncode == 0 and "rule-name-unsafe" not in out(p), out(p)


@pytest.mark.parametrize(
    "name",
    [
        f"x] {VOCAB_TERM}",
        f"x] does not match its own control] {VOCAB_TERM}",
        f"[x]] {VOCAB_TERM} [",
    ],
)
def test_a_row_refused_at_load_with_a_bracket_in_its_name_never_prints_any_of_the_name(tmp_path, server, name):
    server.overlay["private/disclosure-denylist.tsv"] = T.join(["abc", "xyz", "why", name]).encode() + b"\n"
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and "(rules-unusable)" in p.stdout, out(p)
    assert VOCAB_TERM not in out(p) and "x]" not in out(p), out(p)
    assert "rule [name withheld] does not match its own control" in p.stdout


def test_a_head_that_moves_while_the_lists_are_read_fails_closed(tmp_path, server):
    server.move_head_after_files = True
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and "(head-moved)" in p.stdout and "RESULT: green" not in p.stdout, out(p)
    assert sum(1 for c in server.calls if c[1] == f"/repos/{REPO}/pulls/7") == 2  # read once before the lists and once after


def test_the_header_states_what_the_code_does():
    """Every sentence of the header of the script is pinned for the points that went stale once: what is read, how a file is decoded, the mode line, the known limits."""
    doc = (SCRIPTS / "leak_check.py").read_text(encoding="utf-8").split('"""')[1]
    for phrase in (
        "head branch name",
        "author and committer",
        "`pull_request.number` and `pull_request.head.sha`",
        "UTF-16 or UTF-32 with a byte order mark",
        "`unscannable-file`",
        "max age <N> h",
        "release_prep's required line, plus the age limit this run applied",
        "the full id of the overlay commit",
        "private/*.tsv",
        "--max-terms-age-hours",
        "KNOWN LIMITS",
        "spells a term differently from its pattern",
        "fork owner's login",
    ):
        assert phrase in doc, phrase
    for stale in ("scanned as the bytes it decodes to", "It does not read the author or committer", "only `pull_request.number` is read"):
        assert stale not in doc, stale


# ---------------------------------------------------------------------------------------------------------------------------------- every set of the overlay is loaded
# The rules sets are every `private/*.tsv` of the overlay, plus the terms file (required) and the contexts file (optional). The overlay is read at the head of its default branch,
# once, and the first line names every set and the full id of that commit. Any other file under `private/`, or a selected file that cannot be read or parsed, refuses the run.
def set_digest(rel):
    return hashlib.sha256(rel.encode()).hexdigest()[:12]


def printed(rel, held=()):
    """How the output names the set at `rel`: the words of the code for its four constant files, `required set <12 hex>` for a digest-held set, else `set <12 hex>`."""
    if rel in ("private/publish-vocabulary.tsv", "private/disclosure-denylist.tsv", TERMS_PATH, CONTEXTS_PATH):
        return rel
    return ("required set " if hashlib.sha256(rel.encode()).hexdigest() in held else "set ") + set_digest(rel)


def entry_id(name, kind):
    """How the output names an unexpected entry of private/: the first 12 hex of the sha256 of its name, and its type."""
    return f"unexpected entry {hashlib.sha256(name.encode()).hexdigest()[:12]} ({kind})"


def assert_no_overlay_name(p, *names):
    """Neither a name, its stem, nor the invented term inside it is in stdout or stderr."""
    text = out(p)
    for name in names:
        base = name.removeprefix("private/")
        for form in {name, base, base.split(".")[0], base.strip(), base.removeprefix("./")} - {""}:
            assert form not in text, f"an overlay name is printed: {form!r}"
    assert NAME_TERM not in text


def with_extra_set(server, name=EXTRA_SET, rows=EXTRA_ROW):
    server.overlay[name] = rows.encode() if isinstance(rows, str) else rows


def sets_named(line):
    return line.split(", sets: ", 1)[1].split(", ")


def test_a_sixth_tsv_of_the_overlay_is_loaded_and_its_rule_fires(tmp_path, server):
    with_extra_set(server)
    server.pr["title"] = f"about {EXTRA_TERM}"
    p = run_check(tmp_path, server)
    assert p.returncode == 1, out(p)
    assert "title  [extra-set-rule]" in listed(p), p.stdout
    no_term(p)


def test_the_first_line_names_every_set_by_name_and_the_full_overlay_commit(tmp_path, server):
    with_extra_set(server)
    server.overlay["private/neutrality-term-contexts.json"] = json.dumps({"zorp": [r"(?!(?<=\.)(?i:zorp_store)(?![A-Za-z0-9]))"]}).encode()
    p = run_check(tmp_path, server)
    assert p.returncode == 0, out(p)
    first = p.stdout.splitlines()[0]
    assert MODE_RE.match(first), first
    assert f", overlay commit {OVERLAY_SHA}, sets: " in first, first
    assert sets_named(first) == [printed(k) for k in sorted(k for k in server.overlay if k.endswith(".tsv"))] + [TERMS_PATH, CONTEXTS_PATH], first
    assert printed(EXTRA_SET) in first and "zorpvocab" not in first
    no_term(p)


def test_the_first_line_names_the_set_that_is_added_later_with_no_code_change(tmp_path, server):
    before = sets_named(run_check(tmp_path, server).stdout.splitlines()[0])
    with_extra_set(server)
    after = sets_named(run_check(tmp_path, server).stdout.splitlines()[0])
    assert printed(EXTRA_SET) not in before and printed(EXTRA_SET) in after and set(after) - set(before) == {printed(EXTRA_SET)}


def test_the_default_branch_head_is_read_once_and_every_read_is_at_that_commit(tmp_path, server):
    server.overlay_branch, server.overlay_head_moves = "release-line", True  # a push lands right after the head is read
    p = run_check(tmp_path, server)
    assert p.returncode == 0, out(p)
    assert f", overlay commit {OVERLAY_SHA}, sets: " in p.stdout.splitlines()[0]
    assert [c for c in server.calls if c[1].startswith(f"/repos/{OVERLAY}/commits/")] == [("GET", f"/repos/{OVERLAY}/commits/release-line", SECRET)]
    reads = [ref for _rel, ref in server.overlay_refs]
    assert reads and set(reads) == {OVERLAY_SHA}, server.overlay_refs
    assert "private" in [rel for rel, _ref in server.overlay_refs]  # the folder itself was listed, at the same commit


@pytest.mark.parametrize("bad", ["", "abc", "Z" * 40, "ab" * 21])
def test_an_overlay_head_that_is_not_a_full_commit_id_refuses_the_run(tmp_path, server, bad):
    server.overlay_sha = bad
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and p.stdout.splitlines()[0] == "neutrality terms: REQUIRED, REFUSED (overlay-unreadable)", out(p)
    assert not any("/pulls/" in c[1] for c in server.calls)


UNEXPECTED = {
    "a text file": (lambda s: s.overlay.update({"private/notes.txt": b"CONTENTS-OF-THE-NOTES"}), "notes.txt", "file"),
    "a backup of a rules file": (lambda s: s.overlay.update({"private/publish-vocabulary.tsv.bak": VOCAB.encode()}), "publish-vocabulary.tsv.bak", "file"),
    "an upper-case extension": (lambda s: s.overlay.update({"private/extra.TSV": EXTRA_ROW.encode()}), "extra.TSV", "file"),
    "a folder": (lambda s: s.overlay_extra_entries.update({"nested": "dir"}), "nested", "dir"),
    "a link named like a rules file": (lambda s: s.overlay_extra_entries.update({"linked.tsv": "symlink"}), "linked.tsv", "symlink"),
    "a backup of a file named with a private word": (lambda s: s.overlay.update({f"private/{NAME_TERM}-vocabulary.tsv.bak": VOCAB.encode()}), f"{NAME_TERM}-vocabulary.tsv.bak", "file"),
}


@pytest.mark.parametrize("what", sorted(UNEXPECTED))
def test_an_unexpected_entry_under_private_is_refused_by_a_digest_of_its_name_never_its_name_or_contents(tmp_path, server, what):
    mutate, name, kind = UNEXPECTED[what]
    mutate(server)
    server.pr["title"] = f"{VOCAB_TERM} planted, but the rules never loaded"
    p = run_check(tmp_path, server)
    assert p.returncode == 1, out(p)
    assert p.stdout.splitlines()[0] == "neutrality terms: REQUIRED, REFUSED (unexpected-file)", p.stdout
    assert entry_id(name, kind) in out(p) and "CONTENTS-OF-THE-NOTES" not in out(p)
    assert_no_overlay_name(p, name)
    assert not any("/pulls/" in c[1] for c in server.calls)
    no_term(p)


def test_an_entry_type_the_listing_makes_up_is_not_printed(tmp_path, server):
    server.overlay_extra_entries.update({"odd": "glarbnik-kind"})
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and entry_id("odd", "other") in out(p), out(p)
    assert_no_overlay_name(p, "odd", "glarbnik-kind")


def test_a_run_with_a_set_named_after_a_private_word_is_green_and_prints_the_set_only_by_digest(tmp_path, server):
    name = f"private/{NAME_TERM}-allowlist.tsv"
    with_extra_set(server, name=name)
    p = run_check(tmp_path, server)
    assert p.returncode == 0, out(p)
    first = p.stdout.splitlines()[0]
    scope = next(x for x in p.stdout.splitlines() if x.startswith("leak-check scope:"))
    assert f"set {set_digest(name)}" in sets_named(first) and f"set {set_digest(name)}: rules=1 rows=1 sha256=" in scope, p.stdout
    assert_no_overlay_name(p, name)


NEAR_SPELLINGS = {"a trailing space": "zorpheld.tsv ", "a leading dot-slash": "./zorpheld.tsv", "a backup": "zorpheld.tsv.bak", "a decomposed spelling": "zorphe\u0301ld.tsv"}


@pytest.mark.parametrize("what", sorted(NEAR_SPELLINGS))
def test_a_near_spelling_of_a_digest_held_name_is_refused_by_a_digest_of_the_entry_name(tmp_path, server, what):
    held_overlay(server)
    name = NEAR_SPELLINGS[what]
    server.overlay_extra_entries[name] = "file"  # an entry of the listing (the listing is the fake's own, so a name with a slash can be one)
    p = run_check(tmp_path, server, base=make_base(tmp_path, held=HELD))
    assert p.returncode == 1 and p.stdout.splitlines()[0] == "neutrality terms: REQUIRED, REFUSED (unexpected-file)", out(p)
    assert entry_id(name, "file") in out(p)
    assert_no_overlay_name(p, name, HELD_A, HELD_B)


BAD_SETS = {
    "a row without its tabs": (b"SECRETROWTEXT with no tab characters\n", "rules-unusable"),
    "a row whose pattern misses its control": (T.join(["abc", "xyz", "why", "n1"]).encode() + b"\n", "rules-unusable"),
    "a file with no rows": (b"# only a comment\n", "rules-unusable"),
    "a file that is not text": (b"\xff\xfe\x00\x01", "overlay-unreadable"),
    "a zero-byte file": (b"", "rules-unusable"),  # the guard refuses an empty set (no rows), so the run does
}


@pytest.mark.parametrize("what", sorted(BAD_SETS))
def test_a_selected_file_that_cannot_be_read_or_parsed_refuses_the_run_naming_the_set_by_digest(tmp_path, server, what):
    body, cause = BAD_SETS[what]
    with_extra_set(server, rows=body)
    p = run_check(tmp_path, server)
    assert p.returncode == 1, out(p)
    assert p.stdout.splitlines()[0] == f"neutrality terms: REQUIRED, REFUSED ({cause})", p.stdout
    assert set_digest(EXTRA_SET) in out(p) and "SECRETROWTEXT" not in out(p)
    assert_no_overlay_name(p, EXTRA_SET)
    assert not any("/pulls/" in c[1] for c in server.calls)


def test_an_extra_set_refused_by_the_server_with_a_status_names_the_set_by_digest(tmp_path, server):
    with_extra_set(server)
    server.overlay_status[EXTRA_SET] = 403
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and p.stdout.splitlines()[0] == "neutrality terms: REQUIRED, REFUSED (overlay-unreadable)", out(p)
    assert f"set {set_digest(EXTRA_SET)}" in out(p) and "403" in out(p)
    assert_no_overlay_name(p, EXTRA_SET)


@pytest.mark.parametrize("path", ["private/publish-vocabulary.tsv", "private/disclosure-denylist.tsv", TERMS_PATH])
def test_a_missing_required_set_refuses_the_run_naming_the_file(tmp_path, server, path):
    del server.overlay[path]
    server.pr["title"] = f"{VOCAB_TERM} planted, but the rules never loaded"
    p = run_check(tmp_path, server)
    assert p.returncode == 1, out(p)
    assert p.stdout.splitlines()[0] == "neutrality terms: REQUIRED, REFUSED (missing)", p.stdout
    assert path in out(p)
    assert not any("/pulls/" in c[1] for c in server.calls)


def held_overlay(server):
    """Add the two digest-held sets to the fake overlay: the first holds EXTRA_TERM's rule, the second another invented word's."""
    server.overlay[HELD_A] = EXTRA_ROW.replace("extra-set-rule", "held-rule-one").encode()
    server.overlay[HELD_B] = EXTRA_ROW.replace(EXTRA_TERM, "frobnitz").replace("extra-set-rule", "held-rule-two").encode()


HELD = (held_digest(HELD_A), held_digest(HELD_B))


def test_sets_required_by_digest_are_loaded_and_named_when_present(tmp_path, server):
    held_overlay(server)
    server.pr["title"] = f"about {EXTRA_TERM}"
    p = run_check(tmp_path, server, base=make_base(tmp_path, held=HELD))
    assert p.returncode == 1 and "title  [held-rule-one]" in listed(p), out(p)
    assert {f"required set {d[:12]}" for d in HELD} <= set(sets_named(p.stdout.splitlines()[0])), p.stdout
    assert HELD_A not in p.stdout and HELD_B not in p.stdout
    no_term(p)


@pytest.mark.parametrize("gone", [HELD_A, HELD_B])
def test_a_missing_digest_held_set_refuses_the_run_naming_only_the_digest_prefix(tmp_path, server, gone):
    held_overlay(server)
    del server.overlay[gone]
    server.pr["title"] = f"{VOCAB_TERM} planted, but the rules never loaded"
    p = run_check(tmp_path, server, base=make_base(tmp_path, held=HELD))
    assert p.returncode == 1, out(p)
    assert p.stdout.splitlines()[0] == "neutrality terms: REQUIRED, REFUSED (missing)", p.stdout
    assert f"required set {held_digest(gone)[:12]}" in out(p) and "zorpheld" not in out(p)
    other = HELD_B if gone == HELD_A else HELD_A
    assert held_digest(other)[:12] not in out(p)
    assert not any("/pulls/" in c[1] for c in server.calls)


def test_the_shipped_digest_list_is_two_distinct_digests_and_a_run_without_them_names_each_by_prefix(tmp_path, server):
    src = (SCRIPTS / "leak_check.py").read_text(encoding="utf-8")
    held = re.search(r"^HELD_SET_DIGESTS = \((.*)\)$", src, re.M)
    digests = re.findall(r'"([0-9a-f]{64})"', held.group(1))
    assert len(digests) == 2 and digests[0] != digests[1] and held.group(1).count('"') == 4
    p = run_check(tmp_path, server, base=make_base(tmp_path, held=None))  # the script as shipped, against an overlay that lacks both
    assert p.returncode == 1 and p.stdout.splitlines()[0] == "neutrality terms: REQUIRED, REFUSED (missing)", out(p)
    assert all(f"required set {d[:12]}" in out(p) for d in digests), out(p)
    assert "--require-set" not in src
    assert set(re.findall(r"private/[A-Za-z0-9._-]+\.tsv", src)) == {"private/publish-vocabulary.tsv", "private/disclosure-denylist.tsv"}  # no other file name is in the text


def test_no_option_adds_to_or_narrows_the_required_sets(tmp_path, server):
    p = run_check(tmp_path, server, extra_args=" --require-set zorpvocab.tsv")
    assert p.returncode != 0 and "unrecognized arguments" in out(p), out(p)


def test_a_missing_optional_contexts_file_is_not_a_refusal_and_is_not_among_the_sets(tmp_path, server):
    p = run_check(tmp_path, server)
    assert p.returncode == 0 and "private/neutrality-term-contexts.json" not in p.stdout.splitlines()[0], out(p)


def test_an_overlay_with_no_private_folder_refuses_the_run(tmp_path, server):
    server.overlay_status["private"] = 404
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and p.stdout.splitlines()[0] == "neutrality terms: REQUIRED, REFUSED (missing)", out(p)


def fill_listing(server, entries):
    """Make `private/` list exactly `entries` entries, every one a set the check would accept and can read."""
    for i in range(entries - len(server.overlay)):
        server.overlay[f"private/f{i:04d}.tsv"] = EXTRA_ROW.encode()


def test_a_folder_listing_that_may_be_cut_short_refuses_the_run_even_when_every_entry_would_be_accepted(tmp_path, server):
    fill_listing(server, 1000)
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and p.stdout.splitlines()[0] == "neutrality terms: REQUIRED, REFUSED (overlay-unreadable)", out(p)
    assert "may be cut short" in out(p) and not any("/pulls/" in c[1] for c in server.calls)


def test_a_folder_listing_one_short_of_the_limit_is_read_in_full(tmp_path, server):
    fill_listing(server, 999)
    p = run_check(tmp_path, server)
    assert p.returncode == 0 and len(sets_named(p.stdout.splitlines()[0])) == 999, out(p)


# ---------------------------------------------------------------------------------------------------------------------------------- the text digest
def lc_module():
    """The script as a module (its one import, gh_api, sits beside it)."""
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec = importlib.util.spec_from_file_location("lc_digest_under_test", str(SCRIPTS / "leak_check.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(SCRIPTS))


def digest(title, body):
    return lc_module().pr_text_sha256(title, body)


def test_the_digest_is_sha256_over_the_title_one_lf_and_the_body_with_a_known_vector():
    assert digest("T", "B") == "e1725446192b97dc9f6faa7e5c3ebe3960b960b7947a6c0981f69aa6f6af6ce6"  # printf 'T\nB' | shasum -a 256
    assert digest("T", "B") == hashlib.sha256(b"T\nB").hexdigest()


def test_a_null_body_counts_as_the_empty_string_and_the_lf_is_still_there():
    assert digest("T", None) == digest("T", "") == "678f81a714fbc72030f82f9980054d5cf90e6f041a367f7da2f35b0f7dafb0e5"
    assert digest("T", None) != hashlib.sha256(b"T").hexdigest()


def test_the_digest_keeps_crlf_and_does_not_normalise_newlines():
    assert digest("a", "x\r\ny") == "61226d9f0b055f1feb0503ebc23b9f5786035823cadc581021c353e1d70efbca"
    assert digest("a", "x\r\ny") != digest("a", "x\ny")
    assert digest("a\r\nb", "c") == hashlib.sha256(b"a\r\nb\nc").hexdigest()


def test_the_digest_does_not_trim_the_title_or_the_body():
    assert digest("a", "x\n") == "7a0e624fe91589d1deb4c2eb4dd23be329140728ca8c8571bcdc13124cf0f5a2" != digest("a", "x")
    assert digest("a", "  x  ") == "728ab44eb2711a24d58b39d0e9fbbb477cd78b6568a454136adcb1d70b2e08fa"
    assert digest(" a ", "x") == hashlib.sha256(b" a \nx").hexdigest() != digest("a", "x")
    assert digest("a", "\n") != digest("a", "")


def test_the_digest_is_over_utf8_bytes_with_no_unicode_normalisation():
    assert digest("é", "B") == "37bbc32f2cd69f47ba350456a30a9fe81302e250efc23976725deefe52668988"
    assert digest("é", "B") == "b114c700a0a1cd2f00ce630e7ffbf5140a79bb4530a050e5c9220a8cf0a9288c" != digest("é", "B")


def test_a_lone_surrogate_raises_the_error_the_docstring_names():
    mod = lc_module()
    assert "UnicodeEncodeError" in mod.pr_text_sha256.__doc__
    for title, body in (("a\ud800", "B"), ("T", "b\udfff")):
        with pytest.raises(UnicodeEncodeError):
            mod.pr_text_sha256(title, body)


def test_the_digest_refuses_a_title_or_body_that_is_not_text():
    mod = lc_module()
    for title, body in ((None, "B"), (b"T", "B"), ("T", b"B"), ("T", 5)):
        with pytest.raises(TypeError):
            mod.pr_text_sha256(title, body)


# ---------------------------------------------------------------------------------------------------------------------------------- the digest OUTPUT (the shared workflow's `pr_text_sha256`)
# The script appends exactly one line, `pr_text_sha256=<64 hex>`, to the file GITHUB_OUTPUT names, and only on a GREEN run: after the title and body were read in full (the pull
# request's reads all succeeded and the head did not move) and scanned with no finding. A refusal and a red run write NOTHING (the output then reads as the empty string, which
# equals no digest of a re-read, since a digest is always 64 hex). The digest is pr_text_sha256 of the title and body of the FIRST read, the text the scan used.
DIGEST_LINE = re.compile(r"pr_text_sha256=[0-9a-f]{64}\n")
SCAN_FILES = [SHARED_FILE]  # the files that hold the scan pieces and the run line; leak-check.yml only calls the shared file and holds none of them (test_the_calling_file_...)


def run_with_output(tmp_path, server, file=SHARED_FILE, **kw):
    """-> (the process, the text the script wrote to GITHUB_OUTPUT or None when it did not create the file)."""
    target = tmp_path / "gh_output"
    p = run_check(tmp_path, server, run_text=workflow_run_text(file), extra_env={"GITHUB_OUTPUT": str(target)}, **kw)
    return p, (target.read_text(encoding="utf-8") if target.exists() else None)


@pytest.mark.parametrize("file", SCAN_FILES)
def test_the_digest_output_equals_the_digest_of_the_title_and_body_that_were_scanned(tmp_path, server, file):
    server.pr["title"], server.pr["body"] = "a clean title", "a clean body\r\nwith a CRLF and trailing spaces   \n"
    p, written = run_with_output(tmp_path, server, file)
    assert p.returncode == 0, out(p)
    assert written == f"pr_text_sha256={digest('a clean title', server.pr['body'])}\n", written
    assert DIGEST_LINE.fullmatch(written) and written.count("\n") == 1
    assert written.strip().split("=")[1] not in p.stdout, "the digest is an output, not a log line"
    print("digest output == pr_text_sha256(title, body):", written.strip())


def test_the_digest_output_follows_an_edit_and_does_not_normalise_line_endings_or_trailing_space(tmp_path, server):
    server.pr["body"] = "line one\nline two"
    first = run_with_output(tmp_path / "a", server)[1] if (tmp_path / "a").mkdir() is None else None
    server.pr["body"] = "line one\nline two (edited)"
    second = run_with_output(tmp_path / "b", server)[1] if (tmp_path / "b").mkdir() is None else None
    server.pr["body"] = "line one\r\nline two   "
    crlf = run_with_output(tmp_path / "c", server)[1] if (tmp_path / "c").mkdir() is None else None
    assert first == f"pr_text_sha256={digest('a clean title', 'line one' + chr(10) + 'line two')}\n"
    assert second == f"pr_text_sha256={digest('a clean title', 'line one' + chr(10) + 'line two (edited)')}\n" and second != first
    assert crlf == f"pr_text_sha256={digest('a clean title', 'line one' + chr(13) + chr(10) + 'line two   ')}\n" and crlf != first


DIGEST_VECTORS = (  # the cross-repository contract (SDLC.md): literal title, literal body, then the hex. A change to the function goes red here, in the same PR as the new vectors.
    ("T", "B", "e1725446192b97dc9f6faa7e5c3ebe3960b960b7947a6c0981f69aa6f6af6ce6"),
    ("T", None, "678f81a714fbc72030f82f9980054d5cf90e6f041a367f7da2f35b0f7dafb0e5"),
    ("a", "x\r\ny", "61226d9f0b055f1feb0503ebc23b9f5786035823cadc581021c353e1d70efbca"),
)


@pytest.mark.parametrize(("title", "body", "hexdigest"), DIGEST_VECTORS)
def test_the_digest_contract_vectors_are_pinned(title, body, hexdigest):
    assert digest(title, body) == hexdigest


def test_a_null_body_and_an_empty_body_give_the_same_digest_output(tmp_path, server):
    server.pr["body"] = None
    (tmp_path / "n").mkdir()
    null = run_with_output(tmp_path / "n", server)[1]
    server.pr["body"] = ""
    (tmp_path / "e").mkdir()
    empty = run_with_output(tmp_path / "e", server)[1]
    assert null == empty == f"pr_text_sha256={digest('a clean title', '')}\n"


def test_the_digest_output_is_over_the_text_that_was_scanned_not_a_later_read_of_the_title(tmp_path, server):
    """A title edit lands right after the first read: the scan used the first title, so the digest is of that one (the consumer's own re-read then differs and the consumer refuses)."""
    server.title_after_first_read = "a title edited during the run"
    p, written = run_with_output(tmp_path, server)
    assert p.returncode == 0, out(p)
    assert written == f"pr_text_sha256={digest('a clean title', 'a clean body')}\n", written
    assert written != f"pr_text_sha256={digest('a title edited during the run', 'a clean body')}\n"


def test_the_digest_output_holds_one_key_and_nothing_else_in_the_file(tmp_path, server):
    target = tmp_path / "gh_output"
    target.write_text("earlier=step-wrote-this\n", encoding="utf-8")  # the runner's file is shared by the steps: ours appends one line and leaves the rest
    p = run_check(tmp_path, server, run_text=workflow_run_text(SHARED_FILE), extra_env={"GITHUB_OUTPUT": str(target)})
    assert p.returncode == 0, out(p)
    lines = target.read_text(encoding="utf-8").splitlines(keepends=True)
    assert lines[0] == "earlier=step-wrote-this\n" and len(lines) == 2 and DIGEST_LINE.fullmatch(lines[1]), lines


REFUSALS_AND_RED = {
    "a planted leak in the title (the run is red)": lambda s: s.pr.update(title="about quillworks"),
    "a planted leak in the body (the run is red)": lambda s: s.pr.update(body="about marblefoundry"),
    "the head moved while the lists were read": lambda s: setattr(s, "move_head_after_files", True),
    "more files than the list returns": lambda s: setattr(s, "changed_files_override", 3001),
    "an unreadable file (unscannable, red)": lambda s: s.unreadable_blobs.add("src/a.py"),
    "terms older than the limit": lambda s: s.overlay.update({TERMS_PATH: json.dumps(at_age(193)).encode()}),
    "an overlay the token cannot read": lambda s: setattr(s, "overlay_status", {"private": 403}),
}


@pytest.mark.parametrize("what", sorted(REFUSALS_AND_RED))
def test_the_digest_output_is_written_on_no_refusal_and_no_red_run(tmp_path, server, what):
    REFUSALS_AND_RED[what](server)
    p, written = run_with_output(tmp_path, server)
    assert p.returncode == 1, out(p)
    assert written is None, f"GITHUB_OUTPUT was written on a failing run: {written!r}"
    print("no output on:", what)


def test_a_missing_secret_refuses_and_writes_no_digest_output(tmp_path, server):
    p, written = run_with_output(tmp_path, server, secret="")
    assert p.returncode == 1 and written is None, out(p)


def test_a_title_with_a_lone_surrogate_cannot_be_hashed_so_the_run_refuses_and_writes_nothing(tmp_path, server):
    server.pr["title"] = "a title with \ud800 in it"
    p, written = run_with_output(tmp_path, server)
    assert p.returncode == 1 and written is None, out(p)
    assert "Traceback" not in out(p) and "pr-text-unhashable" in out(p), out(p)


def test_a_run_with_no_output_file_named_is_green_and_writes_nothing_anywhere(tmp_path, server):
    p = run_check(tmp_path, server)  # GITHUB_OUTPUT is not in the environment (a local run)
    assert p.returncode == 0, out(p)
    assert not (tmp_path / "gh_output").exists()


def test_the_script_names_github_output_once_and_writes_the_digest_after_the_scan_and_after_the_findings_return():
    """The static half of the pin: one place writes the output, it is called from run() after scan_pr and after the `if findings:` branch has returned (the dynamic half is above)."""
    import ast

    src = (SCRIPTS / "leak_check.py").read_text(encoding="utf-8")
    assert len(re.findall(r"GITHUB_OUTPUT", src.split('"""', 2)[2])) == 1, "GITHUB_OUTPUT is named in more than one place of the code"
    run_fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "run")
    calls = {c.func.id: c.lineno for c in ast.walk(run_fn) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
    returns_on_findings = next(n for n in ast.walk(run_fn) if isinstance(n, ast.If) and ast.unparse(n.test) == "findings")
    assert "write_digest_output" in calls, "run() never writes the digest output"
    assert calls["write_digest_output"] > calls["scan_pr"] and calls["write_digest_output"] > max(n.lineno for n in ast.walk(returns_on_findings) if hasattr(n, "lineno")), calls


def test_a_digest_output_file_that_cannot_be_written_refuses_the_run_and_names_the_cause(tmp_path, server):
    target = tmp_path / "a-folder-not-a-file"
    target.mkdir()
    p = run_check(tmp_path, server, run_text=workflow_run_text(SHARED_FILE), extra_env={"GITHUB_OUTPUT": str(target)})
    assert p.returncode == 1 and "output-unwritable" in out(p) and "RESULT: green" not in p.stdout, out(p)


# ---------------------------------------------------------------------------------------------------------------------------------- the two workflow files run the same scan (the shared leak check's fixed list of pieces)
# THE FIXED LIST. The shared workflow runs every piece below; leak-check.yml, the caller, calls it and holds none (test_the_calling_file_...): the shared file is checked against this one list. A change to the list (a piece added, dropped or renamed) is
# made here, in the same PR as the change to the scan, and updates the checks below with it (SDLC.md, the rule on the shared leak check's scan pieces). Each piece is carried by the script
# step of the file (what it runs and what it is given) and by the script's own code; a piece is MISSING from a file when either half is gone.
SCAN_PIECES = (
    "private terms of every overlay rules set",
    "neutrality terms",
    "builtin rules, mac-address included",
    "planted control",
)


def script_step(wf):
    job = wf["jobs"]["leak-check"]
    return next(x for x in job["steps"] if "run" in x), job["steps"][0]


def missing_pieces(workflow_text, script_src, guard_src):
    """-> the SCAN_PIECES that a workflow file (its text) does not run, given the script's and the guard's source: each piece needs its half in the file's script step and its half in the code."""
    wf = yaml.safe_load(workflow_text)
    steps = wf["jobs"]["leak-check"].get("steps", [])  # a calling job has none
    step, checkout = script_step(wf) if any("run" in x for x in steps) else ({}, {})
    run, env = str(step.get("run", "")), step.get("env") or {}
    runs_script = run.startswith("python3 .github/workflows/scripts/leak_check.py")
    file_side = {
        SCAN_PIECES[0]: runs_script and env.get("OVERLAY_READ_TOKEN") == "${{ secrets.OVERLAY_READ_TOKEN }}" and bool(env.get("LC_OVERLAY_REPO")),
        SCAN_PIECES[1]: runs_script and run == RUN_LINE,
        SCAN_PIECES[2]: runs_script and str(checkout.get("uses", "")).startswith("actions/checkout@"),
        SCAN_PIECES[3]: runs_script,
    }
    code_side = {
        SCAN_PIECES[0]: "def select_sets(" in script_src and "RULES_SET_NAME" in script_src and "load_overlay_rules(" in script_src,
        SCAN_PIECES[1]: 'TERMS_SET = "private/neutrality-terms.json"' in script_src and "--max-terms-age-hours" in script_src,
        SCAN_PIECES[2]: 'Rule("mac-address"' in guard_src and "def load_guard(" in script_src,
        SCAN_PIECES[3]: "def planted_control_failures(" in script_src and 'raise Refusal("controls-failed"' in script_src,
    }
    return [name for name in SCAN_PIECES if not (file_side[name] and code_side[name])]


def real_sources():
    return (SCRIPTS / "leak_check.py").read_text(encoding="utf-8"), GUARD.read_text(encoding="utf-8")


@pytest.mark.parametrize("file", SCAN_FILES)
def test_each_workflow_file_runs_every_piece_of_the_fixed_scan_list(file):
    script_src, guard_src = real_sources()
    assert missing_pieces((WORKFLOWS / file).read_text(encoding="utf-8"), script_src, guard_src) == [], file


def test_the_calling_file_holds_no_scan_piece_and_so_the_comparison_is_red_on_it():
    """The negative control of the comparison: a file that does not run the scan (the caller) is reported as missing every piece, so the green on the shared file is not vacuous."""
    script_src, guard_src = real_sources()
    assert missing_pieces((WORKFLOWS / LC_FILE).read_text(encoding="utf-8"), script_src, guard_src) == list(SCAN_PIECES)


def test_the_fixed_list_is_the_four_pieces_the_shared_workflow_names():
    assert SCAN_PIECES == ("private terms of every overlay rules set", "neutrality terms", "builtin rules, mac-address included", "planted control")


def drop(old, new=""):
    return lambda text: (text.replace(old, new, 1) if old in text else pytest.fail(f"the plant's text is not in the file: {old!r}"))


def on_run_line(old, new=""):
    """The edit applied to the `run:` line of the script step only (the header comments of a file may quote the same words)."""

    def edit(text):
        line = next(x for x in text.splitlines(keepends=True) if x.startswith("        run: "))
        assert old in line, f"the plant's text is not in the run line: {old!r}"
        return text.replace(line, line.replace(old, new, 1), 1)

    return edit


WORKFLOW_PIECE_REMOVALS = {
    "the overlay token is no longer given to the script": (drop("          OVERLAY_READ_TOKEN: ${{ secrets.OVERLAY_READ_TOKEN }}\n"), {SCAN_PIECES[0]}),
    "the overlay repository is no longer named": (drop("          LC_OVERLAY_REPO: 740Dave/factlattice-deploy\n"), {SCAN_PIECES[0]}),
    "the age limit option is removed": (on_run_line(" --max-terms-age-hours 192"), {SCAN_PIECES[1]}),
    "the age limit is loosened": (on_run_line("--max-terms-age-hours 192", "--max-terms-age-hours 999999"), {SCAN_PIECES[1]}),
    "the checkout step is removed (no guard to load)": (lambda t: re.sub(r"      - uses: actions/checkout.*?persist-credentials: false\n", "", t, count=1, flags=re.S), {SCAN_PIECES[2]}),
    "the script step runs another script": (on_run_line("scripts/leak_check.py", "scripts/other.py"), set(SCAN_PIECES)),
    "the script step is replaced by an echo": (lambda t: re.sub(r"        run: python3 .*\n", "        run: echo hi\n", t, count=1), set(SCAN_PIECES)),
}


@pytest.mark.parametrize("file", SCAN_FILES)
@pytest.mark.parametrize("what", sorted(WORKFLOW_PIECE_REMOVALS))
def test_a_workflow_copy_with_one_piece_removed_fails_the_comparison_and_names_the_piece(file, what):
    edit, expected = WORKFLOW_PIECE_REMOVALS[what]
    script_src, guard_src = real_sources()
    text = (WORKFLOWS / file).read_text(encoding="utf-8")
    assert missing_pieces(text, script_src, guard_src) == [], "the control (the unchanged file) must pass first"
    missing = missing_pieces(edit(text), script_src, guard_src)
    assert set(missing) == expected, (what, missing)
    print(f"RED {file}: {what} -> missing {missing}")


CODE_PIECE_REMOVALS = {
    "the rules-set selection is gone": ("script", "def select_sets(", "def select_sets_gone(", {SCAN_PIECES[0]}),
    "the terms file constant is gone": ("script", 'TERMS_SET = "private/neutrality-terms.json"', 'TERMS_SET = "private/other.json"', {SCAN_PIECES[1]}),
    "the mac-address builtin is gone": ("guard", 'Rule("mac-address"', 'Rule("mac-gone"', {SCAN_PIECES[2]}),
    "the planted control is gone": ("script", "def planted_control_failures(", "def planted_control_gone(", {SCAN_PIECES[3]}),
    "a failed control no longer refuses": ("script", 'raise Refusal("controls-failed"', 'raise Refusal("other"', {SCAN_PIECES[3]}),
}


@pytest.mark.parametrize("what", sorted(CODE_PIECE_REMOVALS))
def test_a_code_copy_with_one_piece_removed_fails_the_comparison_for_both_files_naming_the_piece(what):
    which, old, new, expected = CODE_PIECE_REMOVALS[what]
    script_src, guard_src = real_sources()
    assert old in (script_src if which == "script" else guard_src), old
    mutated = (script_src.replace(old, new, 1), guard_src) if which == "script" else (script_src, guard_src.replace(old, new, 1))
    for file in SCAN_FILES:
        missing = missing_pieces((WORKFLOWS / file).read_text(encoding="utf-8"), *mutated)
        assert set(missing) == expected, (file, what, missing)


def test_the_calling_file_runs_nothing_and_the_shared_file_keeps_the_scan_step_the_caller_called_for():
    """leak-check.yml is a caller: one job with `uses:` of the shared file, no steps, the token by name. The scan step, its run line, the runner and the environment are the shared file's."""
    lc, shared = (yaml.safe_load((WORKFLOWS / f).read_text(encoding="utf-8")) for f in (LC_FILE, SHARED_FILE))
    caller, job = lc["jobs"]["leak-check"], shared["jobs"]["leak-check"]
    assert "steps" not in caller and "runs-on" not in caller and "environment" not in caller
    assert caller["uses"].startswith("740Dave/factlattice/.github/workflows/shared-leak-check.yml@")
    assert caller["secrets"] == {"OVERLAY_READ_TOKEN": "${{ secrets.OVERLAY_READ_TOKEN }}"}
    assert caller["permissions"] == job["permissions"] == {"contents": "read", "pull-requests": "read"}
    sh_step, sh_co = script_step(shared)
    assert sh_step["run"] == RUN_LINE
    assert sh_step["env"]["OVERLAY_READ_TOKEN"] == "${{ secrets.OVERLAY_READ_TOKEN }}" and sh_step["env"]["LC_OVERLAY_REPO"]
    assert sh_step["env"]["ALLOWED_TERMS"] == "${{ inputs.allowed_terms }}" and sh_step["id"] == "scan"
    assert sh_co["with"] == {"repository": "${{ job.workflow_repository }}", "ref": "${{ job.workflow_sha }}", "persist-credentials": False}
    assert job["runs-on"] == "ubuntu-latest" and job["environment"] == "leak-check"
    assert shared_step_pin_problems((WORKFLOWS / SHARED_FILE).read_text(encoding="utf-8")) == []


# The two values of the shared file's steps that no other check pins: the checkout action's full-sha `uses:` (exactly as it was on main) and the job's read-only token expression.
CHECKOUT_USES = "actions/checkout@11d5960a326750d5838078e36cf38b85af677262"
TOKEN_EXPRESSION = "${{ github.token }}"


def shared_step_pin_problems(text):
    wf = yaml.safe_load(text)
    step, checkout = script_step(wf)
    out = []
    if str(checkout.get("uses", "")).split(" ")[0] != CHECKOUT_USES:
        out.append("the checkout's `uses:` is not the pinned full-sha action")
    if step["env"].get("GITHUB_TOKEN") != TOKEN_EXPRESSION:
        out.append("GITHUB_TOKEN is not `${{ github.token }}`")
    return out


SHARED_STEP_PLANTS = {
    "the checkout action is a branch": ("actions/checkout@11d5960a326750d5838078e36cf38b85af677262", "actions/checkout@main", "checkout"),
    "the token is a literal": ("GITHUB_TOKEN: ${{ github.token }}", "GITHUB_TOKEN: literal-value", "GITHUB_TOKEN"),
}


@pytest.mark.parametrize("what", sorted(SHARED_STEP_PLANTS))
def test_the_shared_file_pins_its_checkout_action_and_its_token_expression(what):
    old, new, expect = SHARED_STEP_PLANTS[what]
    text = (WORKFLOWS / SHARED_FILE).read_text(encoding="utf-8")
    assert shared_step_pin_problems(text) == [], "the control (the unchanged file) must pass first"
    assert old in text, old
    found = shared_step_pin_problems(text.replace(old, new, 1))
    assert len(found) == 1 and expect in found[0], found


@pytest.mark.parametrize("file", SCAN_FILES)
def test_the_run_line_of_each_workflow_file_is_pinned_exactly(file):
    """The one run line, character for character: 999999 hours, a missing option, a second option or a shell tail is red (the lint accepts any numeric option; this pins the value)."""
    assert workflow_run_text(file) == RUN_LINE, (file, workflow_run_text(file))
    wf = yaml.safe_load((WORKFLOWS / file).read_text(encoding="utf-8"))
    assert sum(1 for x in wf["jobs"]["leak-check"]["steps"] if "run" in x) == 1 and len(wf["jobs"]) == 1


# ---------------------------------------------------------------------------------------------------------------------------------- a digest-held set is never printed by name
# The log of a public repository's CI is public, so a set whose required status is held by digest is printed, everywhere, as `required set <first 12 hex of its digest>`: on the first
# line, in the scope line and in every refusal. A plain-named set keeps its path. Each output path below is pinned with the invented names HELD_A and HELD_B.
def assert_held_not_named(p, which=(HELD_A, HELD_B)):
    for name in which:
        for form in (name, name.removeprefix("private/"), name.removesuffix(".tsv")):
            assert form not in out(p), f"a digest-held set is printed by name: {form!r}"


def test_the_first_line_names_a_digest_held_set_by_its_prefix_and_a_plain_set_by_its_path(tmp_path, server):
    held_overlay(server)
    with_extra_set(server)
    p = run_check(tmp_path, server, base=make_base(tmp_path, held=HELD))
    assert p.returncode == 0, out(p)
    names = sets_named(p.stdout.splitlines()[0])
    assert printed(EXTRA_SET) in names and f"required set {HELD[0][:12]}" in names and f"required set {HELD[1][:12]}" in names, names
    assert len(names) == len(DEFAULT_SETS) + 3
    assert_held_not_named(p)


def test_the_scope_line_and_the_counts_never_print_a_digest_held_set_by_name(tmp_path, server):
    held_overlay(server)
    server.pr["title"] = f"about {EXTRA_TERM} and frobnitz"
    p = run_check(tmp_path, server, base=make_base(tmp_path, held=HELD))
    assert p.returncode == 1, out(p)
    scope = next(x for x in p.stdout.splitlines() if x.startswith("leak-check scope:"))
    assert f"required set {HELD[0][:12]}: rules=1 rows=1 sha256=" in scope and f"required set {HELD[1][:12]}: rules=1 rows=1 sha256=" in scope, scope
    assert "title  [held-rule-one]" in listed(p) and "title  [held-rule-two]" in listed(p)
    assert_held_not_named(p)


HELD_FAULTS = {
    "a row without its tabs": (lambda s, n: s.overlay.update({n: b"SECRETROWTEXT with no tabs\n"}), "rules-unusable"),
    "a file with no rows": (lambda s, n: s.overlay.update({n: b"# only a comment\n"}), "rules-unusable"),
    "a file that is not text": (lambda s, n: s.overlay.update({n: b"\xff\xfe\x00\x01"}), "overlay-unreadable"),
    "a status other than 200": (lambda s, n: s.overlay_status.update({n: 403}), "overlay-unreadable"),
}


@pytest.mark.parametrize("what", sorted(HELD_FAULTS))
@pytest.mark.parametrize("name", [HELD_A, HELD_B])
def test_a_refusal_about_a_digest_held_set_names_it_by_prefix_only(tmp_path, server, what, name):
    held_overlay(server)
    mutate, cause = HELD_FAULTS[what]
    mutate(server, name)
    p = run_check(tmp_path, server, base=make_base(tmp_path, held=HELD))
    assert p.returncode == 1 and p.stdout.splitlines()[0] == f"neutrality terms: REQUIRED, REFUSED ({cause})", out(p)
    assert f"required set {held_digest(name)[:12]}" in out(p), out(p)
    assert "SECRETROWTEXT" not in out(p)
    assert_held_not_named(p)


def test_a_folder_entry_that_is_not_a_file_and_is_named_like_a_digest_held_set_is_named_by_prefix(tmp_path, server):
    held_overlay(server)
    del server.overlay[HELD_A]
    server.overlay_extra_entries.update({HELD_A.removeprefix("private/"): "dir"})
    p = run_check(tmp_path, server, base=make_base(tmp_path, held=HELD))
    assert p.returncode == 1 and p.stdout.splitlines()[0] == "neutrality terms: REQUIRED, REFUSED (unexpected-file)", out(p)
    assert entry_id(HELD_A.removeprefix("private/"), "dir") in out(p)
    assert_held_not_named(p, (HELD_A,))


# ---------------------------------------------------------------------------------------------------------------------------------- three tests the loader's reviews left owed
def test_a_red_run_with_a_set_named_after_a_private_word_never_prints_the_name_and_prints_the_digest_prefix(tmp_path, server):
    name = f"private/{NAME_TERM}-allowlist.tsv"
    with_extra_set(server, name=name)
    server.pr["title"] = f"fix the {VOCAB_TERM} case"  # a finding from a built-in set, with the odd-named set loaded beside it
    p = run_check(tmp_path, server)
    assert p.returncode == 1, out(p)
    assert "title  [vocab-vendor]" in listed(p), out(p)
    assert f"set {set_digest(name)}" in sets_named(p.stdout.splitlines()[0]), p.stdout
    assert f"set {set_digest(name)}: rules=1 rows=1 sha256=" in out(p)
    assert_no_overlay_name(p, name)  # the name, its stem and the private word, on stdout and on stderr


MAX_UNEXPECTED = 10  # the most unexpected entries the refusal lists by identifier; the rest are a count


def test_more_than_the_listed_number_of_unexpected_entries_prints_the_tail_as_a_count_and_no_name(tmp_path, server):
    names = [f"{NAME_TERM}-stray-{i:02d}.txt" for i in range(MAX_UNEXPECTED + 3)]
    for n in names:
        server.overlay_extra_entries[n] = "file"
    p = run_check(tmp_path, server)
    assert p.returncode == 1 and p.stdout.splitlines()[0] == "neutrality terms: REQUIRED, REFUSED (unexpected-file)", out(p)
    assert f"holds {len(names)} entr(ies)" in out(p) and " and 3 more;" in out(p), out(p)
    shown = sorted({entry_id(n, "file") for n in names})[:MAX_UNEXPECTED]
    assert all(s in out(p) for s in shown)
    assert out(p).count("unexpected entry ") == MAX_UNEXPECTED  # the tail is a number, not a list
    assert_no_overlay_name(p, *names)
    assert "stray" not in out(p)


CONSTANT_CASE_VARIANTS = {
    "the vocabulary file": "private/Publish-Vocabulary.tsv",
    "the denylist file": "private/DISCLOSURE-DENYLIST.tsv",
    "the terms file": "private/Neutrality-Terms.json",
    "the contexts file": "private/NEUTRALITY-TERM-CONTEXTS.json",
}


@pytest.mark.parametrize("what", sorted(CONSTANT_CASE_VARIANTS))
def test_a_case_variant_of_a_constant_path_is_printed_by_digest_and_never_as_its_listing_string(tmp_path, server, what):
    name = CONSTANT_CASE_VARIANTS[what]
    stem = name.removeprefix("private/")
    if name.endswith(".tsv"):
        with_extra_set(server, name=name, rows=EXTRA_ROW)  # a plain extra rules set: loaded, and printed as a digest
        want = f"set {set_digest(name)}"
    else:
        server.overlay_extra_entries[stem] = "file"  # not a selected file at all: an unexpected entry
        want = entry_id(stem, "file")
    p = run_check(tmp_path, server)
    assert want in out(p), out(p)
    # the case-preserving spellings: the constant the code prints for its own file is the lower-case one, so these can only be the listing's
    for form in (name, stem, stem.split(".")[0]):
        assert form not in out(p), f"a listing string is printed: {form!r}"
