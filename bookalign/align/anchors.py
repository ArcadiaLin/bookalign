"""Optional lexical evidence for scripts shared by the two editions."""

from collections import Counter, defaultdict
from math import sqrt
import re
import unicodedata


# Match individual Han characters across Japanese and Chinese. A complete word
# is a more useful cue for Latin scripts. No language dictionary is required.
_TERM = re.compile(r"[一-鿿㐀-䶿]|[a-zà-öø-ÿ]{3,}")
_MAX_FREQUENCY = 6

type Anchor = tuple[int, float]  # target index and strength, never a probability
type Anchors = dict[int, Anchor]


def _postings(texts: list[str]) -> dict[str, list[int]]:
    postings = defaultdict(list)
    for i, text in enumerate(texts):
        normalized = unicodedata.normalize("NFKC", text.casefold())
        for word in set(_TERM.findall(normalized)):
            if len(postings[word]) <= _MAX_FREQUENCY:
                postings[word].append(i)
    return postings


def _vote(best: Anchors, i: int, j: int, value: float) -> None:
    previous = best.get(i)
    if previous is None or value > previous[1]:
        best[i] = j, value
    elif value == previous[1]:
        best[i] = -1, value  # neither row wins a tie


def lexical_anchors(source: list[str], target: list[str]) -> Anchors:
    """Return only mutual, unambiguous best matches near the chapter diagonal."""
    left = _postings(source)
    right = _postings(target)
    scores = Counter()
    radius = max(3, 0.08 * len(target))
    # Sorting keeps floating point additions reproducible across hash seeds.
    for word in sorted(left.keys() & right.keys()):
        rows, columns = left[word], right[word]
        if max(len(rows), len(columns)) > _MAX_FREQUENCY:
            continue
        weight = 1 / sqrt(len(rows) * len(columns))
        for i in rows:
            center = (i + 0.5) * len(target) / len(source) - 0.5
            for j in columns:
                if abs(center - j) <= radius:
                    scores[i, j] += weight

    by_src, by_tgt = {}, {}
    for (i, j), weight in scores.items():
        weight = round(weight, 9)
        _vote(by_src, i, j, weight)
        _vote(by_tgt, j, i, weight)
    return {
        i: (j, min(weight, 2.0))
        for i, (j, weight) in by_src.items()
        if weight >= 1 and j >= 0 and by_tgt[j][0] == i
    }
