"""Read-only queues over an existing alignment, independent of its producer."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby

from bookalign.align.path import Steps, spans
from bookalign.models.types import AlignmentResult, Segment


@dataclass(frozen=True)
class Unit:
    text: str
    count: int  # underlying segments, e.g. sentences inside one paragraph


@dataclass(frozen=True)
class Row:
    """A run of draft pairs that ends at a unit boundary on both sides."""
    start: int
    stop: int
    i: int
    k: int
    j: int
    l: int


@dataclass(frozen=True)
class Queues:
    left: list[Unit]
    right: list[Unit]
    rows: list[Row]
    source_spine: int | None
    target_spine: int | None

    @property
    def bounds(self) -> tuple[int, int]:
        return self.rows[0].start, self.rows[-1].stop


def _units(segments: list[Segment], paragraphs: bool) -> tuple[list[Unit], dict[int, int]]:
    units = []
    ends = {0: 0}
    cursor = 0
    if paragraphs:
        groups = (list(group) for _, group in groupby(segments, lambda s: (s.chapter_idx, s.paragraph_idx)))
    else:
        groups = ([s] for s in segments)
    for group in groups:
        if any(not isinstance(s.text, str) or not s.text.strip() for s in group):
            raise ValueError("A queue contains an empty text unit. Use an empty side for a gap.")
        units.append(Unit(" ".join(s.text for s in group), len(group)))
        cursor += len(group)
        ends[cursor] = len(units)
    return units, ends


def build_queues(alignment: AlignmentResult, start: int, stop: int, level: str) -> Queues:
    """Project sentence pairs onto the smallest complete paragraph groups.

    The caller isolates chapters, explicit jobs, locks and user-selected endpoints.
    Coordinates in rows are local unit indices. Pair coordinates are book-wide.
    """
    pairs = alignment.pairs[start:stop]
    left = [s for p in pairs for s in p.source]
    right = [s for p in pairs for s in p.target]
    paragraphs = level == "paragraph" and alignment.granularity in ("sentence", "mixed")
    a, ends_a = _units(left, paragraphs)
    b, ends_b = _units(right, paragraphs)
    rows = []
    i = j = s = t = 0
    begin = start
    for pos, pair in enumerate(pairs, start + 1):
        s += len(pair.source)
        t += len(pair.target)
        if s in ends_a and t in ends_b:
            k, l = ends_a[s], ends_b[t]
            rows.append(Row(begin, pos, i, k, j, l))
            begin, i, j = pos, k, l
    if not rows or begin != stop:
        raise ValueError("Queue does not end on a complete unit boundary")
    return Queues(a, b, rows, left[0].chapter_idx if left else None,
                  right[0].chapter_idx if right else None)


def expand_path(alignment: AlignmentResult, queues: Queues, rows: list[Row], path: Steps) -> Steps:
    """Map a closed unit path back to sentence counts, preserving unchanged subpaths."""
    a, b = rows[0].i, rows[0].j
    old = {(r.i, r.k, r.j, r.l): r for r in rows}
    result = []
    i = k = j = l = 0
    for i, k, j, l in spans(path):
        original = old.get((a + i, a + k, b + j, b + l))
        if original is not None:
            result.extend((len(p.source), len(p.target)) for p in alignment.pairs[original.start:original.stop])
        else:
            result.append((sum(u.count for u in queues.left[a + i:a + k]),
                           sum(u.count for u in queues.right[b + j:b + l])))
    if a + k != rows[-1].k or b + l != rows[-1].l:
        raise ValueError("Queue path does not rejoin both ends of the original interval")
    return tuple(result)


@dataclass(frozen=True)
class Match:
    """Choice for an item on the opposite queue. A gap and an abstention differ."""
    start: int | None
    stop: int | None
    probability: float
    gap: bool = False


@dataclass(frozen=True)
class Prefix:
    steps: Steps
    weakest: float
    reason: str


def reciprocal_prefix(
    left: list[Match], right: list[Match], *, more_left: bool, more_right: bool,
) -> Prefix:
    """Only advance through mutually supported groups. Never consume a speculative gap.

    A one-sided prefix needs a following reciprocal link. Trailing gaps require
    explicit votes and both visible ends, after at least one positive match.
    Leave a unit of lookahead on an open edge so a split is not cut in half.
    """
    i = j = 0
    steps = []
    weakest = 1.0

    def result(reason):
        return Prefix(tuple(steps), weakest, reason)

    def confirmed(items, start, stop):
        return all(x.probability > 0.5 and (x.start, x.stop) == (start, stop) and not x.gap for x in items)

    def gap(x):
        return x.gap and x.probability > 0.5

    while i < len(left) and j < len(right):
        a, b = i, j
        while a < len(left) and gap(left[a]):
            a += 1
        while b < len(right) and gap(right[b]):
            b += 1
        if a > i and b > j:
            return result("both_unmatched")
        if a == len(left) or b == len(right):
            return result("no_anchor")
        x, y = left[a], right[b]
        if x.start is None or y.start is None or min(x.probability, y.probability) <= 0.5:
            return result("uncertain_link")
        k, l = y.stop, x.stop
        if (x.start != b or y.start != a or k is None or l is None
                or not a < k <= len(left) or not b < l <= len(right)
                or not confirmed(left[a:k], b, l) or not confirmed(right[b:l], a, k)):
            return result("nonreciprocal")
        if (more_left or more_right) and (k == len(left) or l == len(right)):
            return result("lookahead")
        steps.extend([(1, 0)] * (a - i))
        steps.extend([(0, 1)] * (b - j))
        steps.append((k - a, l - b))
        weakest = min(weakest, *(m.probability for m in left[i:k] + right[j:l]))
        i, j = k, l
    if more_left or more_right:
        return result("lookahead")
    tail = left[i:] + right[j:]
    if tail:
        if not steps or not all(map(gap, tail)):
            return result("unconfirmed_tail")
        weakest = min(weakest, *(m.probability for m in tail))
        steps.extend([(1, 0)] * (len(left) - i))
        steps.extend([(0, 1)] * (len(right) - j))
    return result("closed")
