"""parse_text is LINEAR in the number of headings.

It was quadratic: every id-bearing heading rescanned the heading list from the start for the end of its
content, and walked back over every earlier heading for its nearest ancestor. Measured on trunk 1712eb3
(flat file, 7 properties per node): 10k nodes 1.97 s, 20k 7.2 s, 50k 43.9 s, 100k 177 s (exponent 1.95).

Two guards:

* SPEED, as a RATIO and not a wall clock (machines vary): doubling the heading count must not much more
  than double the time. A quadratic parser gives about 3.9; a linear one about 2.1; the bound is 3.0.
  The small and large measurements are taken alternately so a change in machine load hits both.
* BEHAVIOUR, against a deliberately naive reference (the two original scans, written out in this file
  from the text alone): the end of each node's content and its parent_section must be exactly what the
  nearest-ancestor and next-heading definitions give, over random heading shapes that include dividers
  (headings with no id), skipped levels and repeated levels.
"""

from __future__ import annotations

import random
import re
import time

from factlattice import parser

_FLAT_SIZES = (20_000, 40_000)
_RATIO_BOUND = 3.0


def _flat_file(n: int) -> str:
    out = ['---\nlts: "1.1"\ntitle: "scaling"\n---\n\n# Scaling [SCALE-ROOT]\n\n']
    for i in range(n):
        out.append(
            "## Card %06d [SCALE-%06d]\n\n- fl: FL-SYN\n- identity: ID-%06d\n- touched-by: [MUT-%03d]\n"
            "- mated-with: [SCALE-%06d]\n- quality: pass\n- baseline: %064x\n\n" % (i, i, i // 2, i % 50, i ^ 1, i * 7919)
        )
    return "".join(out)


def _timed_parse(text: str) -> float:
    t = time.perf_counter()
    parser.parse_text(text, "scale.lts")
    return time.perf_counter() - t


def _measure_ratio(rounds: int = 3) -> tuple[float, float, float]:
    """Alternate small, large, small, large, ...; the best of each. Returns (ratio, best_small, best_large)."""
    small, large = (_flat_file(n) for n in _FLAT_SIZES)
    best_small = best_large = float("inf")
    for _ in range(rounds):
        best_small = min(best_small, _timed_parse(small))
        best_large = min(best_large, _timed_parse(large))
    return best_large / best_small, best_small, best_large


def test_parse_time_is_linear_in_heading_count():
    ratio, t_small, t_large = _measure_ratio()
    print(f"scaling ratio {ratio:.3f} ({t_small:.2f}s -> {t_large:.2f}s)")
    assert ratio < _RATIO_BOUND, (
        f"parse_text time grew x{ratio:.2f} for x2 headings ({_FLAT_SIZES[0]} -> {_FLAT_SIZES[1]}: "
        f"{t_small:.2f}s -> {t_large:.2f}s); linear is ~2.0, quadratic ~4.0, bound {_RATIO_BOUND}"
    )


_HEAD = re.compile(r"^(#{1,6}) (.*)$")


def _reference(text: str):
    """The ORIGINAL definitions, naive and quadratic on purpose: (id, line_range, parent) per id heading."""
    lines = text.splitlines()
    heads = []  # (line_idx, level, id or None)
    for i, ln in enumerate(lines):
        m = _HEAD.match(ln)
        if m:
            idm = re.search(r"\[([A-Z][A-Z0-9-]*)\]\s*$", m.group(2))
            heads.append((i, len(m.group(1)), idm.group(1) if idm else None))
    idxs = [h[0] for h in heads]
    out = []
    for hpos, (line_idx, level, nid) in enumerate(heads):
        if nid is None:
            continue
        end = len(lines)
        for later in idxs:
            if later > line_idx:
                end = later
                break
        parent = None
        for prev in range(hpos - 1, -1, -1):
            if heads[prev][1] < level and heads[prev][2] is not None:
                parent = heads[prev][2]
                break
        out.append((nid, (line_idx + 1, end), parent))
    return out


def _random_doc(rnd: random.Random, n_heads: int) -> str:
    parts = []
    for k in range(n_heads):
        level = rnd.choice((1, 1, 2, 2, 2, 3, 3, 4, 5, 6))
        if rnd.random() < 0.3:
            parts.append("#" * level + f" divider {k}")  # no id: a divider, mints no node
        else:
            parts.append("#" * level + f" Node {k} [ND-{k:04d}]")
        parts.extend(["", f"- k{k}: v"] * rnd.choice((0, 1, 2)))
        if rnd.random() < 0.5:
            parts.append("")
    return "\n".join(parts) + "\n"


def _random_docs():
    rnd = random.Random(113)
    for _ in range(300):
        yield _random_doc(rnd, rnd.randint(1, 40))


def test_parent_and_content_end_match_the_naive_definitions():
    checked = 0
    for trial, text in enumerate(_random_docs()):
        want = _reference(text)
        pf = parser.parse_text(text, "rand.lts")
        got = [(nd.id, nd.line_range, nd.parent_section) for nd in pf.nodes if nd.definition_form != "list_item"]
        assert got == want, f"trial {trial}: parent_section / line_range diverge from the naive definitions"
        checked += len(want)
    assert checked > 1000  # the control that the comparison saw nodes: a zero-node run would pass vacuously


def test_a_divider_neither_parents_nor_pops():
    # B is a child of A (h2 under h1). The id-less h2 divider between them must not become B's parent
    # and must not hide A from C (h3 under A's subtree via B? no: C is h2, so its parent is A).
    pf = parser.parse_text(_DIVIDER_DOC, "d.lts")
    assert {nd.id: nd.parent_section for nd in pf.nodes} == {"N-A": None, "N-B": "N-A", "N-C": "N-A", "N-D": "N-C"}
    # the divider ends B's content: next heading of ANY kind
    assert {nd.id: nd.line_range for nd in pf.nodes}["N-B"] == (3, 4)


_DIVIDER_DOC = "# A [N-A]\n\n## B [N-B]\n\n## divider\n\n## C [N-C]\n\n### D [N-D]\n"


def _assert_heading_lines_are_ordered_and_one_per_line(text: str) -> int:
    """The content end is read as "the next heading entry". That is only right while the parser's heading list is
    strictly increasing in line index with one entry per line. Seen through public results: every node starts on a
    heading line the coverage record names, and its content ends on the very next heading line of ANY kind (or at
    the end of the file), so node ranges are non-empty, in order, and do not overlap."""
    pf = parser.parse_text(text, "inv.lts")
    n_lines = len(text.splitlines())
    heading_lines = sorted(i for i, br in pf.coverage.consumed.items() if br in (parser.BRANCH_HEADING_NODE, parser.BRANCH_HEADING_DIVIDER))
    assert heading_lines == sorted(set(heading_lines))
    prev_end = 0
    count = 0
    for nd in pf.nodes:
        if nd.definition_form == "list_item":
            continue
        start, end = nd.line_range[0] - 1, nd.line_range[1]
        assert start in heading_lines, f"{nd.id} does not start on a recorded heading line"
        later = [h for h in heading_lines if h > start]
        assert end == (later[0] if later else n_lines), f"{nd.id}: content end is not the next heading line"
        assert end > start, f"{nd.id}: empty or inverted line range"
        assert start >= prev_end, f"{nd.id}: range overlaps the previous node's"
        prev_end = end
        count += 1
    return count


def test_heading_entries_are_strictly_increasing_with_one_per_line():
    seen = sum(_assert_heading_lines_are_ordered_and_one_per_line(t) for t in _random_docs())
    seen += _assert_heading_lines_are_ordered_and_one_per_line(_DIVIDER_DOC)
    assert seen > 1000  # it looked at nodes: a vacuous run would pass
