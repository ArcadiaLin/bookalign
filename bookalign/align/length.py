"""CPU paragraph alignment using Gale–Church length evidence and optional text cues.

The reported margin is the extra path cost if a chosen step is forbidden
inside the final search band. It is not a probability of correctness.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass
from math import ceil, erfc, inf, isfinite, log, sqrt
import re
import unicodedata

from bookalign.align.base import BaseAligner
from bookalign.align.anchors import Anchors, lexical_anchors
from bookalign.align.path import Steps, spans


CPU_ALIGNERS = ("length", "length-rules", "length-anchors")

# Negative log priors favour a single pair over merges and omissions.
_MOVES = (
    (1, 1, -log(0.89)), (1, 2, -log(0.045)), (2, 1, -log(0.045)),
    (2, 2, -log(0.011)), (1, 0, -log(0.01)), (0, 1, -log(0.01)),
)
_NUMBERS = re.compile(r"\d+")
_ADDITION = re.compile(r"^(?:[（(【\[]?(?:译注|譯注|编者按|編者按|译者按|譯者按)|translator.?s note|editor.?s note)", re.I)
_CLOSERS = ' \n\t」』”’"\')）】'


@dataclass(frozen=True)
class LengthAnalysis:
    steps: Steps
    margins: tuple[float, ...]
    cost: float
    band: int
    ratio: float


@dataclass(frozen=True, slots=True)
class _Features:
    size: int
    numbers: tuple[str, ...]
    question: bool
    addition: bool


def _features(texts: list[str]) -> list[list[_Features]]:
    single = []
    for text in texts:
        plain = unicodedata.normalize("NFKC", text).strip()
        single.append(_Features(
            max(len(plain), 1), tuple(_NUMBERS.findall(plain)),
            plain.rstrip(_CLOSERS).endswith("?"), bool(_ADDITION.match(plain)),
        ))
    double = [
        _Features(a.size + b.size, a.numbers + b.numbers, b.question, a.addition or b.addition)
        for a, b in zip(single, single[1:])
    ]
    return [[], single, double]


class LengthCosts:
    """Reuse one length ratio for a complete slice and its local alternatives."""

    def __init__(
        self, source: list[str], target: list[str], *, rules: bool,
        ratio: float | None = None, use_questions: bool | None = None,
        anchors: Anchors | None = None,
    ):
        self.n, self.m = len(source), len(target)
        self.src, self.tgt = _features(source), _features(target)
        self.rules = rules
        self.anchors = anchors or {}
        # Editions can mark questions very differently. Ignore this cue when
        # fewer than two thirds could possibly match across the whole slice.
        if use_questions is None:
            counts = [sum(x.question for x in side[1]) for side in (self.src, self.tgt)]
            use_questions = min(counts) > 0 and 3 * min(counts) >= 2 * max(counts)
        self.use_questions = use_questions
        if ratio is None:
            src_total = sum(x.size for x in self.src[1] if not (rules and x.addition))
            tgt_total = sum(x.size for x in self.tgt[1] if not (rules and x.addition))
            ratio = (tgt_total or 1) / (src_total or 1)
        if not isfinite(ratio) or ratio <= 0:
            raise ValueError("Length ratio must be finite and positive")
        self.ratio = ratio

    def cost(self, i: int, j: int, move: int) -> float:
        a, b, penalty = _MOVES[move]
        if not a or not b:
            item = self.tgt[b][j] if b else self.src[a][i]
            if self.rules and item.addition:
                return 0.5
            return penalty + 0.009 * item.size * (self.ratio if a else 1)
        left, right = self.src[a][i], self.tgt[b][j]
        x, y = left.size * self.ratio, right.size
        # Two-sided normal tail, using the mean length in target characters.
        z = abs(x - y) / sqrt(6.8 * (x + y))
        score = penalty - log(max(erfc(z), 1e-30))
        if self.rules:
            if left.numbers != right.numbers:
                score += 5.0 if left.numbers and right.numbers else 3.0
            if self.use_questions and left.question != right.question:
                score += 1.0
            if left.addition != right.addition:
                score += 6.0
            if self.anchors:
                # The path stays free to ignore a false friend. Discount
                # many-to-many groups that could capture an anchor by chance.
                for row in range(i, i + a):
                    anchor = self.anchors.get(row)
                    if anchor and j <= anchor[0] < j + b:
                        score -= 4 * anchor[1] / (a + b)
        return score

    def moves(self, i: int, j: int, lo: list[int], hi: list[int]):
        for move, (a, b, _) in enumerate(_MOVES):
            k, l = i + a, j + b
            if k <= self.n and lo[k] <= l <= hi[k]:
                yield k, l, move, self.cost(i, j, move)

    def best_paths(self, limit: int = 5, *, allow_merges: bool = True) -> list[tuple[float, Steps]]:
        """Exact k-best paths for a small fixed-boundary review window."""
        if max(self.n, self.m) > 32 or not 1 <= limit <= 32:
            raise ValueError("Local candidate search supports up to 32 units per side and 32 paths")
        lo = [0] * (self.n + 1)
        hi = [self.m] * (self.n + 1)
        table = {(0, 0): [(0.0, ())]}
        for i in range(self.n + 1):
            for j in range(self.m + 1):
                current = table[i, j] = sorted(table[i, j])[:limit]
                for k, l, _, cost in self.moves(i, j, lo, hi):
                    if not allow_merges and (k - i > 1 or l - j > 1):
                        continue
                    dest = table.setdefault((k, l), [])
                    dest.extend((v + cost, path + ((k - i, l - j),)) for v, path in current)
        return table[self.n, self.m]


def _solve(model: LengthCosts, band: int, max_cells: int) -> LengthAnalysis | None:
    n, m = model.n, model.m
    centers = [round(i * m / n) for i in range(n + 1)]
    lo = [max(0, center - band) for center in centers]
    hi = [min(m, center + band) for center in centers]
    widths = [right - left + 1 for left, right in zip(lo, hi)]
    if sum(widths) > max_cells:
        raise ValueError("Length alignment exceeds the cell budget. Split the chapter into smaller slices.")

    # One double and one traceback byte per cell; reverse scores use three rows.
    forward = [array("d", [inf]) * w for w in widths]
    trace = [bytearray([255]) * w for w in widths]
    forward[0][0] = 0.0
    for i, row in enumerate(forward):
        for offset, value in enumerate(row):
            if value == inf:
                continue
            j = offset + lo[i]
            for k, l, move, cost in model.moves(i, j, lo, hi):
                index = l - lo[k]
                if value + cost < forward[k][index]:
                    forward[k][index] = value + cost
                    trace[k][index] = move

    steps = []
    i, j = n, m
    while i or j:
        move = trace[i][j - lo[i]]
        if move == 255 or (j == lo[i] > 0) or (j == hi[i] < m):
            return None
        a, b, _ = _MOVES[move]
        steps.append((a, b))
        i -= a
        j -= b
    path = tuple(reversed(steps))
    total = forward[n][-1]

    # Every path crosses each cut i+j=t exactly once. For a chosen step, use
    # the cut immediately after its start. The cheapest different edge crossing
    # that cut gives the exact best alternative, including steps that skip rows.
    cuts = [-1] * (n + m)
    chosen = {}
    for index, (i, k, j, l) in enumerate(spans(path)):
        cuts[i + j] = index
        chosen[i, j] = (k, l)
    alternatives = [inf] * len(path)
    reverse = [None] * 3
    for i in range(n, -1, -1):
        row = reverse[i % 3] = array("d", [inf]) * widths[i]
        if i == n:
            row[-1] = 0.0
        for j in range(hi[i], lo[i] - 1, -1):
            offset = j - lo[i]
            before = forward[i][offset]
            best = row[offset]
            for k, l, _, cost in model.moves(i, j, lo, hi):
                suffix = cost + reverse[k % 3][l - lo[k]]
                if suffix < best:
                    best = suffix
                if chosen.get((i, j)) == (k, l):
                    continue
                through = before + suffix
                for index in cuts[i + j:k + l]:
                    if index >= 0 and through < alternatives[index]:
                        alternatives[index] = through
            row[offset] = best
    # No alternative in a restricted band supplies no evidence of reliability.
    margins = tuple(max(0.0, value - total) if value != inf else 0.0 for value in alternatives)
    return LengthAnalysis(path, margins, total, band, model.ratio)


class LengthAligner(BaseAligner):
    """Offline alignment for ordered paragraphs. No optional dependencies."""

    score_kind = "path_margin"
    granularity = "paragraph"

    def __init__(self, *, rules: bool = False, anchors: bool = False,
                 band: int = 24, max_cells: int = 4_000_000):
        if type(band) is not int or type(max_cells) is not int or band < 1 or max_cells < 1:
            raise ValueError("band and max_cells must be positive")
        self.rules = rules or anchors
        self.anchors = anchors
        self.name = "length-anchors" if anchors else ("length-rules" if rules else "length")
        self.band = band
        self.max_cells = max_cells

    @classmethod
    def from_name(cls, name: str) -> LengthAligner:
        if name not in CPU_ALIGNERS:
            raise ValueError(f"Unknown length aligner: {name}")
        return cls(rules=name != "length", anchors=name == "length-anchors")

    def analyze(self, source: list[str], target: list[str]) -> LengthAnalysis:
        hints = lexical_anchors(source, target) if self.anchors else None
        model = LengthCosts(source, target, rules=self.rules, anchors=hints)
        if not source or not target:
            steps = ((1, 0),) * len(source) + ((0, 1),) * len(target)
            cost = sum(model.cost(i, j, 4 if source else 5) for i, _, j, _ in spans(steps))
            return LengthAnalysis(steps, (0.0,) * len(steps), cost, 0, model.ratio)
        band = min(model.m, max(self.band, ceil(model.m / model.n)))
        while True:
            result = _solve(model, band, self.max_cells)
            if result is not None:
                return result
            if band == model.m:
                raise ValueError("No monotone alignment path")
            band = min(model.m, band * 2)

    def align(self, src_texts: list[str], tgt_texts: list[str]):
        result = self.analyze(src_texts, tgt_texts)
        return [
            (list(range(i, k)), list(range(j, l)), margin)
            for (i, k, j, l), margin in zip(spans(result.steps), result.margins, strict=True)
        ]
