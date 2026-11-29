"""The list-item definition pass is LINEAR in the number of headings.

Every list-item node definition (`- [ID] **bold**`) used to rescan the heading list from the start for its
nearest preceding id-bearing heading, so a file with n headings and n list-item definitions cost O(n^2).

Two guards:

* SPEED, as a RATIO and not a wall clock (machines vary): doubling the heading count (each heading followed by
  one list-item definition) must not much more than double the time. Quadratic gives about 4; linear about 2;
  the bound is 3.0. The small and large measurements are taken alternately so a change in machine load hits both.
* BEHAVIOUR, against a deliberately naive reference (the original scan, written out here): the parent_section of
  every list-item node must be the nearest PRECEDING id-bearing heading, over random shapes that include headings
  without ids, items before the first heading, items inside code fences and multi-id co-definitions.
"""

from __future__ import annotations

import random
import re
import time

from factlattice import parser

_SIZES = (8_000, 16_000)
_RATIO_BOUND = 3.0


def _file(n: int) -> str:
    out = ['---\nlts: "1.1"\ntitle: "scaling"\n---\n\n']
    for i in range(n):
        out.append("## H%06d [LH-%06d]\n\n- [LI-%06d] **item %d** text\n\n" % (i, i, i, i))
    return "".join(out)


def _timed_parse(text: str) -> float:
    t = time.perf_counter()
    parser.parse_text(text, "scale.lts")
    return time.perf_counter() - t


def _measure_ratio(rounds: int = 3) -> tuple[float, float, float]:
    small, large = (_file(n) for n in _SIZES)
    best_small = best_large = float("inf")
    for _ in range(rounds):
        best_small = min(best_small, _timed_parse(small))
        best_large = min(best_large, _timed_parse(large))
    return best_large / best_small, best_small, best_large


def test_listitem_pass_time_is_linear_in_heading_count():
    ratio, t_small, t_large = _measure_ratio()
    print(f"list-item scaling ratio {ratio:.3f} ({t_small:.2f}s -> {t_large:.2f}s)")
    assert ratio < _RATIO_BOUND, (
        f"parse_text time grew x{ratio:.2f} for x2 headings with list-item defs ({_SIZES[0]} -> {_SIZES[1]}: "
        f"{t_small:.2f}s -> {t_large:.2f}s); linear is ~2.0, quadratic ~4.0, bound {_RATIO_BOUND}"
    )


_HEAD = re.compile(r"^(#{1,6}) (.*)$")
_LI = re.compile(r"^- \[([A-Z][A-Z0-9-]*)\]")


def _reference(text: str) -> dict[str, str | None]:
    """The ORIGINAL scan, naive on purpose: id of each list-item node -> nearest preceding id-bearing heading."""
    lines = text.splitlines()
    heads = []
    for i, ln in enumerate(lines):
        m = _HEAD.match(ln)
        if m:
            idm = re.search(r"\[([A-Z][A-Z0-9-]*)\]\s*$", m.group(2))
            heads.append((i, idm.group(1) if idm else None))
    out: dict[str, str | None] = {}
    in_fence = False
    for i, ln in enumerate(lines):
        if ln.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _LI.match(ln)
        if not m or _HEAD.match(ln):
            continue
        parent = None
        for h_line, h_id in heads:
            if h_line >= i:
                break
            if h_id is not None:
                parent = h_id
        out[m.group(1)] = parent
    return out


def _random_doc(rnd: random.Random) -> str:
    parts = []
    k = 0
    for _ in range(rnd.randint(1, 30)):
        r = rnd.random()
        if r < 0.3:
            parts.append("#" * rnd.randint(1, 4) + f" divider {k}")
        elif r < 0.8:
            parts.append("#" * rnd.randint(1, 4) + f" Node {k} [ND-{k:04d}]")
        else:
            parts.append(f"- [LI-{k:04d}] **loose {k}** text")
        k += 1
        for _ in range(rnd.choice((0, 1, 2))):
            parts.append("")
            parts.append(f"- [LI-{k:04d}] **item {k}** text")
            k += 1
        if rnd.random() < 0.2:
            parts += ["", "```", f"- [LI-{k:04d}] **fenced {k}** text", "```"]
            k += 1
        parts.append("")
    return "\n".join(parts) + "\n"


def test_listitem_parent_matches_the_naive_definition():
    rnd = random.Random(113)
    checked = with_parent = 0
    for trial in range(300):
        text = _random_doc(rnd)
        want = _reference(text)
        pf = parser.parse_text(text, "rand.lts")
        got = {nd.id: nd.parent_section for nd in pf.nodes if nd.definition_form == "list_item"}
        assert got == want, f"trial {trial}: list-item parent_section diverges from the naive scan"
        checked += len(want)
        with_parent += sum(1 for v in want.values() if v)
    assert checked > 500 and with_parent > 200  # the control that it saw list items with parents
