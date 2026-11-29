"""The disclosure guard's built-in `mac-address` rule.

Every address below is BUILT AT RUN TIME from parts, so this file holds no address-shaped string and passes the
guard it tests. The pairs used (`02`, then ascending pairs) are not a real device's vendor prefix; the documentation
range is spelled from the pairs of its own prefix.
"""

import importlib.util
import pathlib

import pytest

GUARD = pathlib.Path(__file__).resolve().parents[1] / "tools" / "disclosure_guard.py"
RULE = "mac-address"


def _load():
    spec = importlib.util.spec_from_file_location("dg_under_test_mac", str(GUARD))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dg = _load()
PAIRS = ["02", "1a", "2B", "3c", "4D", "5e"]
DOC = ["00", "00", "5E", "00", "53"]  # the first five pairs of the documentation range


def mac(pairs, sep=":"):
    return sep.join(pairs)


def hits(line):
    return [r.name for r in dg._matches(dg.BUILTIN_RULES, line)]


def test_the_rule_is_a_builtin_named_mac_address():
    assert RULE in [r.name for r in dg.BUILTIN_RULES], "no builtin rule named mac-address"


@pytest.mark.parametrize("sep", [":", "-"])
def test_six_pairs_match_with_either_separator(sep):
    assert RULE in hits("device " + mac(PAIRS, sep) + " seen")


def test_lowercase_matches():
    assert RULE in hits(mac([p.lower() for p in PAIRS]))


def test_uppercase_matches():
    assert RULE in hits(mac([p.upper() for p in PAIRS], "-"))


def test_at_line_start_and_end_matches():
    assert RULE in hits(mac(PAIRS))
    assert RULE in hits("(" + mac(PAIRS) + ")")


@pytest.mark.parametrize("sep", [":", "-"])
@pytest.mark.parametrize("case", [str.upper, str.lower])
@pytest.mark.parametrize("last", ["00", "ff", "A1"])
def test_documentation_range_is_exempt(sep, case, last):
    assert RULE not in hits(mac([case(p) for p in DOC + [last]], sep))


def test_a_time_range_is_not_a_mac_address():
    t = ["12", "50", "36"], ["12", "57", "22"]
    assert RULE not in hits("took " + ":".join(t[0]) + "-" + ":".join(t[1]))


def test_alternating_separators_do_not_match():
    assert RULE not in hits(PAIRS[0] + ":" + PAIRS[1] + "-" + PAIRS[2] + ":" + PAIRS[3] + "-" + PAIRS[4] + ":" + PAIRS[5])
    assert RULE not in hits(PAIRS[0] + "-" + PAIRS[1] + ":" + PAIRS[2] + "-" + PAIRS[3] + ":" + PAIRS[4] + "-" + PAIRS[5])


def test_one_odd_separator_among_five_does_not_match():
    for i in range(5):
        seps = [":"] * 5
        seps[i] = "-"
        line = PAIRS[0] + "".join(s + p for s, p in zip(seps, PAIRS[1:]))
        assert RULE not in hits(line), i


def test_a_neighbouring_range_is_not_exempt():
    assert RULE in hits(mac(["00", "00", "5E", "00", "54", "07"]))


@pytest.mark.parametrize("sep", [":", "-"])
def test_seven_pairs_do_not_match(sep):
    assert RULE not in hits(mac(PAIRS + ["6f"], sep))
    assert RULE not in hits(mac(["6f"] + PAIRS, sep))


def test_twelve_hex_digits_without_separators_do_not_match():
    assert RULE not in hits("".join(PAIRS))


def test_the_dotted_form_is_deliberately_not_matched():
    assert RULE not in hits("02ab.cd01.2345")


def test_a_hex_digit_directly_before_or_after_blocks_the_match():
    assert RULE not in hits("f" + mac(PAIRS))
    assert RULE not in hits(mac(PAIRS) + "f")


@pytest.mark.parametrize("sep", [":", "-"])
@pytest.mark.parametrize(
    "shape",
    [
        "mac:{m}",
        "MAC={m}",
        "dev-{m}",
        "dev_{m}",
        "from {m}: ARP",
        "{m}:eth0",
        "{m}-eth0",
        "({m})",
        "{m}",
        "{m}, next",
        "dead:{m}",
    ],
)
def test_a_real_address_next_to_a_word_or_punctuation_matches(shape, sep):
    assert RULE in hits(shape.format(m=mac(PAIRS, sep)))


def test_a_trailing_colon_or_leading_hyphen_does_not_hide_an_address():
    assert RULE in hits(mac(PAIRS) + ":")
    assert RULE in hits(mac(PAIRS) + "-")
    assert RULE in hits("-" + mac(PAIRS))


@pytest.mark.parametrize("sep", [":", "-"])
def test_eight_pairs_do_not_match(sep):
    assert RULE not in hits(mac(PAIRS + ["6f", "70"], sep))


def test_a_uuid_does_not_match():
    u = "-".join(["123e4567", "e89b", "12d3", "a456", "426614174000"])
    assert RULE not in hits(u)
    assert RULE not in hits("id " + u + " end")


def test_ipv6_does_not_match():
    assert RULE not in hits(":".join(["2001", "0db8", "85a3", "0000", "0000", "8a2e", "0370", "7334"]))
    assert RULE not in hits("fe80::" + ":".join(["02", "1a", "2b", "3c"]))


def test_known_limit_two_addresses_joined_by_one_hyphen_are_not_matched():
    # pinned as a LIMIT, not a goal: the two halves read as a longer run of pairs. If a later change finds them, update the why-text too.
    assert RULE not in hits(mac(PAIRS) + "-" + mac(PAIRS))
    r = next(x for x in dg.BUILTIN_RULES if x.name == RULE)
    assert "Known limit" in r.why and "hyphen" in r.why


def test_the_rule_names_the_exemption_in_its_why_and_has_a_firing_control():
    r = next(x for x in dg.BUILTIN_RULES if x.name == RULE)
    assert "00:00:5E:00:53" in r.why.replace("‑", "-") or "documentation" in r.why
    assert "documentation" in r.why and "dotted" in r.why
    assert r.rx.search(r.control)
    assert not any(p in r.control.lower() for p in ("00:00:5e", "00-00-5e"))


def test_selftest_controls_pass_with_the_rule_loaded():
    assert dg._control_failures(list(dg.BUILTIN_RULES), echo=None) == []


def test_tree_scan_reports_rule_and_count_never_the_matched_text(tmp_path):
    import subprocess
    import sys

    t = tmp_path / "repo"
    t.mkdir()
    (t / "PUBLISH-EXCLUDE").write_text("nothing/   # placeholder\n", encoding="utf-8")
    (t / "a.txt").write_text("host " + mac(PAIRS) + "\n", encoding="utf-8")
    # synthetic private-file stand-ins: an empty private file makes --tree refuse, so each holds one made-up row
    vocab, deny = tmp_path / "vocab.tsv", tmp_path / "deny.tsv"
    vocab.write_text("\t".join(["quillworks", "built by quillworks inc", "a vendor name", "vendor-name"]) + "\n", encoding="utf-8")
    deny.write_text("\t".join(["marblefoundry", "a marblefoundry order", "a customer name", "customer-name"]) + "\n", encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "FACTLATTICE_PUBLISH_VOCAB": str(vocab), "FACTLATTICE_DISCLOSURE_RULES": str(deny)}
    r = subprocess.run([sys.executable, str(GUARD), "--tree", "."], cwd=str(t), env=env, capture_output=True, text=True, timeout=60)
    out = r.stdout + r.stderr
    assert "a.txt:1  [mac-address]" in out, out
    assert "'mac-address': 1" in out, out
    assert mac(PAIRS) not in out and mac(PAIRS).lower() not in out
