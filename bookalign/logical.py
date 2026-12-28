"""Find complete, corresponding chapter sequences independently of spine boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby
import re

from bookalign.chapters import standalone_chapter_number
from bookalign.models.types import BookExtraction

_LATIN = re.compile(r"^(?:cap[ií]tulo|chapter)\s+([ivxlcdm]{1,14}|\d{1,6})(?:$|[.:：—–-])", re.I)
_ROMAN = re.compile(r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})")
_VALUES = dict(zip("IVXLCDM", (1, 5, 10, 50, 100, 500, 1000)))
_PART = re.compile(r"^(?:(?:primera|segunda|tercera|cuarta|quinta|sexta|séptima|octava|novena|décima)"
                   r"\s+parte\b|part\s+(?:[ivxlcdm]+|\d+)\b|第[一二三四五六七八九十\d]+[部卷])", re.I)
_END = re.compile(r"(?:fin(?:is)?|the end|全书完|全書完)[.。]?", re.I)


def heading_number(segment):
    """Use a whole block or a numbered title with an explicit delimiter, never a filename."""
    if segment.paratext_kind not in ("body", "chapter_heading"):
        return None
    text = " ".join(segment.text.split())
    if len(text) > 400:
        return None
    if match := _LATIN.match(text):
        token = match[1].upper()
        if token.isdecimal():
            return int(token)
        if _ROMAN.fullmatch(token):
            values = [_VALUES[c] for c in token]
            return sum(-x if x < y else x for x, y in zip(values, values[1:] + [0]))
        return None
    return standalone_chapter_number(text)


@dataclass(frozen=True)
class Section:
    """Half-open paragraph offsets into a single original extraction."""
    start: int
    stop: int
    volume: int = 0
    number: int = 0

    def ranges(self, view: BookExtraction) -> list[list[int]]:
        records = view.paragraph_segments[self.start:self.stop]
        return [[sp, pp[0], pp[-1]] for sp, rows in groupby(records, lambda r: r.segment.chapter_idx)
                if (pp := [r.segment.paragraph_idx for r in rows])]


def sections(view: BookExtraction, side: str) -> list[Section]:
    """Keep every interval. Explicitly separate unpaired material, including between volumes."""
    units = [r.segment for r in view.paragraph_segments]
    starts = []
    volume = last = 0
    for i, seg in enumerate(units):
        n = heading_number(seg)
        if n is None:
            continue
        if n == 1 and last != 1:
            volume += 1
        elif n != last + 1 or not volume:
            raise ValueError(f"Check {side} numbering at spine {seg.chapter_idx}, paragraph {seg.paragraph_idx}. "
                             f"Expected chapter {last + 1}, found {n}")
        starts.append((i, volume, n))
        last = n
    if len(starts) < 2:
        raise ValueError(f"Too few numbered {side} headings to rebuild chapters")

    by_document = all(units[i].paragraph_idx == 0 for i, _, _ in starts)
    sections = []

    def keep(a, b):
        while a < b:
            end = a + 1
            while end < b and units[end].chapter_idx == units[a].chapter_idx:
                end += 1
            sections.append(Section(a, end))
            a = end

    cursor = 0
    for index, (start, vol, num) in enumerate(starts):
        keep(cursor, start)
        end, next_vol, _ = starts[index+1] if index + 1 < len(starts) else (len(units), None, None)
        if by_document:
            # Keep introductions, interludes and end matter in separate source files.
            boundary = next((p for p in range(start + 1, end)
                             if units[p].chapter_idx != units[start].chapter_idx), end)
            if vol == next_vol and any(s.alignment_role == "align" for s in units[boundary:end]):
                raise ValueError(f"Check unnumbered {side} text between chapters at spine {units[boundary].chapter_idx}")
            end = boundary
        elif vol != next_vol:
            closing = [p for p in range(start+1, end) if _END.fullmatch(units[p].text.strip())]
            if len(closing) == 1:
                end = closing[0] + 1
            elif next_vol is not None or closing or units[start].chapter_idx != units[end - 1].chapter_idx:
                raise ValueError(f"Check the end of {side} volume {vol} after spine {units[start].chapter_idx}")
        elif end > start+1 and _PART.match(" ".join(units[end-1].text.split())):
            end -= 1  # An interior part title does not renumber the chapters.
        if not any(s.alignment_role == "align" for s in units[start+1:end]):
            raise ValueError(f"No {side} prose after volume {vol}, chapter {num}")
        sections.append(Section(start, end, vol, num))
        cursor = end
    keep(cursor, len(units))
    return sections


def corresponding_sections(source, target):
    """Require an exact signature, including restarts. Never zip unrelated chapter lists."""
    parts = [sections(view, side) for view, side in zip((source, target), ("source", "target"))]
    left, right = [[(p.volume, p.number) for p in book if p.number] for book in parts]
    if left != right:
        first = next((i for i, (a, b) in enumerate(zip(left, right)) if a != b), min(len(left), len(right)))
        raise ValueError(f"Different volume or chapter sequences at position {first + 1}. "
                         f"Found {len(left)} and {len(right)} chapters")
    return parts
