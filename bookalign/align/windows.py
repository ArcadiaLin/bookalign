"""Select bounded, non-overlapping review windows without consulting labels or a model."""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from itertools import zip_longest

from bookalign.align.length import LengthCosts
from bookalign.align.anchors import lexical_anchors
from bookalign.align.path import Steps, encode, spans


@dataclass(frozen=True)
class Window:
    start: int
    stop: int
    source_start: int
    source_stop: int
    target_start: int
    target_stop: int
    reasons: tuple[str, ...]
    candidates: tuple[Steps, ...]
    priority: float

    def summary(self) -> dict:
        return {
            "pairs": [self.start, self.stop],
            "source": [self.source_start, self.source_stop],
            "target": [self.target_start, self.target_stop],
            "reasons": self.reasons,
            "candidates": [encode(path) for path in self.candidates],
        }


def _candidate_paths(model, original, count, diverse):
    # Always present the current path. Reserve room for omissions/additions
    # that would otherwise be crowded out by slightly different merge points.
    regular = model.best_paths(count)
    skips = model.best_paths(count, allow_merges=False) if diverse else []
    candidates = [original]
    for choices in zip_longest(regular, skips):
        for option in choices:
            if option and option[1] not in candidates:
                candidates.append(option[1])
                if len(candidates) == count:
                    return tuple(candidates)
    return tuple(candidates)


def _intervals(flags: dict, total: int, stride: int):
    """Group nearby risks with context, then fill long quiet gaps with sparse checks."""
    merged = []
    for index in flags:
        start, stop = max(0, index - 3), min(total, index + 4)
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], stop)
        else:
            merged.append((start, stop))
    cursor = 0
    for start, stop in [*merged, (total, total)]:
        if stride:
            for pos in range(cursor, start, stride):
                length = min(start - pos, stride)
                if length >= 6:
                    offset = pos + max(0, (length - 8) // 2)
                    yield offset, offset + min(length, 8), ("spot_check",)
        # A compensating omission and insertion may be far apart. Leave room
        # for both to fall inside one fixed-boundary question.
        for pos in range(start, stop, 12):
            end = min(pos + 12, stop)
            reasons = tuple(sorted({flags[k] for k in range(pos, end) if k in flags}))
            if reasons:
                yield pos, end, reasons
        cursor = stop


def review_intervals(
    steps: Steps, margins: tuple[float, ...] | None, *, stride: int = 32, addition=None,
):
    """Share risk and spot-check selection without having to generate alternative paths."""
    if type(stride) is not int or (stride != 0 and stride < 6):
        raise ValueError("Use a stride of at least 6 or 0 to disable spot checks")
    if margins is not None and len(steps) != len(margins):
        raise ValueError("Expected one margin per path step")
    threshold = max(0.6, median(margins) * 0.25) if margins else 0.0
    flags = {}
    for index, (a, b) in enumerate(steps):
        if not (a and b):
            if (addition and margins and margins[index] > 3.0 and a + b == 1 and addition(index)):
                continue
            flags[index] = "one_sided"
        elif margins and margins[index] <= threshold:
            flags[index] = "low_margin"
        elif (a, b) != (1, 1) and (not margins or margins[index] <= 1.5):
            flags[index] = "split_merge"
    return _intervals(flags, len(steps), stride)


def review_windows(
    source: list[str], target: list[str], steps: Steps, margins: tuple[float, ...] | None,
    *, rules: bool, stride: int = 32, candidates: int = 5, diverse: bool = True,
    anchors: bool = False,
    manual_range: tuple[int, int] | None = None,
) -> list[Window]:
    """Return half-open coordinates relative to one chapter or explicit slice."""
    if stride != 0 and stride < 6:
        raise ValueError("Use a stride of at least 6 or 0 to disable spot checks")
    if not 2 <= candidates <= 12:
        raise ValueError("Expected 2 to 12 candidates")
    if margins is not None and len(steps) != len(margins):
        raise ValueError("Expected one margin per path step")
    bounds = list(spans(steps))
    if not bounds:
        if source or target:
            raise ValueError("Path does not cover the provided window")
        return []
    if (bounds[-1][1], bounds[-1][3]) != (len(source), len(target)):
        raise ValueError("Path does not cover the provided window")
    model = LengthCosts(source, target, rules=rules)
    hints = lexical_anchors(source, target) if anchors else {}

    def is_addition(index):
        i, k, j, _ = bounds[index]
        return (model.src[1][i] if k > i else model.tgt[1][j]).addition

    if manual_range is not None:
        start, stop = manual_range
        if not 0 <= start < stop <= len(steps) or stop - start > 32:
            raise ValueError("Select 1 to 32 steps in this chapter")
        intervals = [(start, stop, ("manual",))]
    else:
        intervals = review_intervals(steps, margins, stride=stride, addition=is_addition if rules else None)
    result = []
    for start, stop, reasons in intervals:
        i, _, j, _ = bounds[start]
        _, k, _, l = bounds[stop - 1]
        original = steps[start:stop]
        options = (original,)
        if 0 < k - i <= 32 and 0 < l - j <= 32:
            local_hints = {x - i: (hints[x][0] - j, hints[x][1]) for x in range(i, k) if x in hints}
            local = LengthCosts(source[i:k], target[j:l], rules=rules, ratio=model.ratio,
                                use_questions=model.use_questions, anchors=local_hints)
            options = _candidate_paths(local, original, candidates, diverse)
        priority = 0.0 if margins is None else min(margins[start:stop])
        result.append(Window(start, stop, i, k, j, l, reasons, options, priority))
    return result
