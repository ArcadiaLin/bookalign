"""Bounded target ranges per source unit, with deterministic path reconstruction."""

from __future__ import annotations

from bookalign.align.path import Steps, spans


def link_options(steps: Steps, radius: int = 2) -> list[dict[str, tuple[int, int] | None]]:
    """Offer nearby singletons, adjacent pairs, the original range and omission."""
    if radius < 0:
        raise ValueError("Link radius cannot be negative")
    m = sum(b for _, b in steps)
    options = []
    for i, k, j, l in spans(steps):
        if i == k:
            continue
        ranges = set()
        for start in range(max(0, j - radius), min(m, max(j + 1, l) + radius)):
            for stop in range(start + 1, min(start + 2, m) + 1):
                ranges.add((start, stop))
        if l > j:
            ranges.add((j, l))
        choices = {f"t{a + 1}" if b == a + 1 else f"t{a + 1}_{b}": (a, b) for a, b in sorted(ranges)}
        choices["omitted"] = None
        options.extend([choices] * (k - i))
    return options


def path_from_links(links: list[tuple[int, int] | None], target_count: int) -> Steps:
    """Reject crossings and partial overlaps rather than guessing their meaning."""
    path = []
    cursor = 0
    previous = None
    for link in links:
        if link is None:
            path.append((1, 0))
        elif link == previous:
            a, b = path[-1]
            path[-1] = a + 1, b
        else:
            start, end = link
            if not cursor <= start < end <= target_count:
                raise ValueError("Conflicting target ranges")
            path.extend([(0, 1)] * (start - cursor))
            path.append((1, end - start))
            cursor = end
        previous = link
    path.extend([(0, 1)] * (target_count - cursor))
    return tuple(path)
