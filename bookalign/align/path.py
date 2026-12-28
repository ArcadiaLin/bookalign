"""Monotone paths use lengths, not absolute coordinates or model-specific scores."""

from collections.abc import Iterable, Iterator

type Step = tuple[int, int]
type Steps = tuple[Step, ...]


def spans(steps: Steps) -> Iterator[tuple[int, int, int, int]]:
    """Yield half-open source and target ranges; a step may skip either side."""
    i = j = 0
    for a, b in steps:
        if type(a) is not int or type(b) is not int or min(a, b) < 0 or a + b == 0:
            raise ValueError(f"Invalid alignment step: {(a, b)}")
        yield i, i + a, j, j + b
        i += a
        j += b


def encode(steps: Iterable[Step]) -> str:
    return " ".join(f"{a}:{b}" for a, b in steps)


def decode(value: str, n: int, m: int) -> Steps:
    if not isinstance(value, str):
        raise ValueError("Expected a space-separated alignment path")
    steps = []
    for item in value.split():
        a, b = item.split(":")
        if not a.isdecimal() or not b.isdecimal() or not (int(a) or int(b)):
            raise ValueError(f"Invalid alignment step: {item}")
        steps.append((int(a), int(b)))
    end_i = sum(a for a, _ in steps)
    end_j = sum(b for _, b in steps)
    if (end_i, end_j) != (n, m):
        raise ValueError(f"Alignment covers {(end_i, end_j)} paragraphs, expected {(n, m)}")
    return tuple(steps)
