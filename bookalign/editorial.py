"""Paragraph-level reading plans independent of the aligner and the EPUB renderer."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from itertools import groupby
from pathlib import Path
import re

from bookalign.align.queues import build_queues
from bookalign.alignment_json import load_alignment_result
from bookalign.epub.structure import Volume, plain, read_volume, reading_language, tag, ui_text
from bookalign.models.types import AlignmentResult

SIDES = ("source", "target")
type Row = list[list[int]]
SCENE = re.compile(r"[＊*✽✳⁂◆◇❖※§·•∴✤]{1,8}")
_HEADING = re.compile(r"第[一二三四五六七八九十百〇零0-9０-９]+[章节節回卷部篇]")
PAUSE = re.compile(r"[.…⋯。・]{2,}")


@dataclass
class Edition:
    result: AlignmentResult
    books: tuple[Volume, Volume]
    hashes: dict[str, str]


def load_edition(source: Path, target: Path, alignment: Path, *, restore_printed_notes=False) -> Edition:
    files = {"source": source, "target": target, "alignment": alignment}
    hashes = {key: sha256(path.read_bytes()).hexdigest() for key, path in files.items()}
    result = load_alignment_result(alignment)
    if not result.pairs:
        raise ValueError("The reading edition requires aligned chapters")
    books = tuple(read_volume(files[side], result, side, restore_printed_notes=restore_printed_notes)
                  for side in SIDES)
    return Edition(result, books, hashes)


def _chapters(result):
    """Keep physical coordinates. Only an established slice may disambiguate a gap."""
    matches = [defaultdict(set), defaultdict(set)]
    jobs = [defaultdict(set), defaultdict(set)]
    positions = []
    for pair in result.pairs:
        coords = [{s.chapter_idx for s in getattr(pair, side)} for side in SIDES]
        if any(len(values) > 1 for values in coords):
            raise ValueError("Split cross-chapter pairs before planning a reading edition")
        left, right = (next(iter(values), None) for values in coords)
        positions.append((left, right, pair.job_id))
        if left is not None and right is not None:
            for i, (sp, other) in enumerate(((left, right), (right, left))):
                matches[i][sp].add(other)
                if pair.job_id:
                    jobs[i][sp, pair.job_id].add(other)
    keys = []
    for left, right, job in positions:
        if left is None or right is None:
            i = int(left is None)
            sp = right if i else left
            options = jobs[i].get((sp, job)) or matches[i][sp]
            if len(options) != 1:
                raise ValueError("Ambiguous single-sided paragraph. Use distinct jobs for chapter slices.")
            other, = options
            left, right = (other, sp) if i else (sp, other)
        if len(matches[0][left]) > 1 and len(matches[1][right]) > 1:
            raise ValueError("Split a many-to-many chapter mapping before typesetting")
        keys.append((left, right))
    start = 0
    for spines, items in groupby(keys):
        stop = start + sum(1 for _ in items)
        yield spines, start, stop
        start = stop


def _restore(rows, book, sp, side, bounds):
    """Restore each retained paragraph exactly once, including at a document seam."""
    begin, end = bounds
    expected = [p for p in book.blocks[sp] if begin <= p < end and (sp, p) not in book.note_blocks]
    cursor = 0
    restored = []
    for row in rows:
        if row[side]:
            while cursor < len(expected) and expected[cursor] < row[side][0]:
                extra = [[], []]
                extra[side] = [expected[cursor]]
                restored.append(extra)
                cursor += 1
            # The two halves of a translated passage may straddle a plate.
            # Restore only a verified caption, preserving the original order.
            end_at = cursor
            while end_at < len(expected) and expected[end_at] <= row[side][-1]:
                end_at += 1
            actual = expected[cursor:end_at]
            if [p for p in actual if (sp, p) not in book.captions or p in row[side]] != row[side]:
                raise ValueError("Split a row containing a note or an interior retained block first")
            row[side] = actual
            cursor = end_at
        restored.append(row)
    for p in expected[cursor:]:
        extra = [[], []]
        extra[side] = [p]
        restored.append(extra)
    return restored


def _ornament(book, sp, items):
    if len(items) != 1:
        return ""
    text = plain(book.blocks[sp][items[0]])
    if SCENE.fullmatch(text):
        return "break"
    if items[0] == 0 and _HEADING.fullmatch(text):
        return "heading"
    return ""


def _unify_breaks(rows, books, spines, fixed):
    """Match the same sequence of ornaments between anchors, even beside one-sided prose."""
    out = []
    for anchored, group in groupby(rows, lambda row: all(row) or row in fixed):
        run = list(group)
        if anchored:
            out.extend(run)
            continue
        cuts = [[], []]
        for i, row in enumerate(run):
            side = 0 if row[0] else 1
            kind = _ornament(books[side], spines[side], row[side])
            if kind:
                cuts[side].append((kind, i))
        if not cuts[0] or [kind for kind, _ in cuts[0]] != [kind for kind, _ in cuts[1]]:
            out.extend(run)
            continue
        starts = [0, 0]
        for (_, left), (_, right) in zip(*cuts):
            out.extend(r for i, r in enumerate(run)
                       if (r[0] and starts[0] <= i < left) or (r[1] and starts[1] <= i < right))
            out.append([run[left][0], run[right][1]])
            starts = [left + 1, right + 1]
        out.extend(r for i, r in enumerate(run) if i >= starts[0 if r[0] else 1])
    return out


def _chapter(edition, spines, start, stop, number, bounds):
    result, books = edition.result, edition.books
    q = build_queues(result, start, stop, "paragraph")
    rows, fixed = [], []
    for r in q.rows:
        pairs = result.pairs[r.start:r.stop]
        row = [sorted({s.paragraph_idx for p in pairs for s in getattr(p, side)}) for side in SIDES]
        if any(p.locked for p in pairs):
            fixed.append(row)
        rows.append(row)
    for side, (book, sp) in enumerate(zip(books, spines)):
        rows = _restore(rows, book, sp, side, bounds[side])
    rows = _unify_breaks(rows, books, spines, fixed)
    title, headings, breaks = f"第{number}章", [], []
    for row in rows:
        kinds = [_ornament(book, sp, ids) for book, sp, ids in zip(books, spines, row)]
        if kinds == ["break", "break"]:
            breaks.append(row)
        if kinds == ["heading", "heading"]:
            names = [plain(book.blocks[sp][0]) for book, sp in zip(books, spines)]
            if names[0] == names[1]:
                title = names[0]
                headings.append(row)
    return {"source": spines[0], "target": spines[1], "title": title, "rows": rows,
            "headings": headings, "breaks": breaks, "locked": fixed}


def _page(book, side, sp, last, language):
    nodes = list(book.blocks[sp].values())
    role = "reference" if sp < last else "appendix"
    title = ui_text(language, f"{'原书' if side == 'source' else '译本'}资料 {sp + 1}")
    root = book.documents[sp][1]
    if any(pos[0] == sp and any(ref.getroottree().getroot() is not root for ref in note.references)
           for pos, note in book.notes.items()):
        role, title = "notes", "注解"
    elif nodes and (tag(nodes[0]) in ("h1", "h2") or len(plain(nodes[0])) <= 32):
        title = plain(nodes[0])
    return {"side": side, "spine": sp, "role": role, "title": title}


def _parts(edition):
    """A chapter may consist of adjacent 1:N or N:1 jobs, never a guessed pairing."""
    result = edition.result
    runs = list(_chapters(result))
    bounds = [[[0, float("inf")] for _ in SIDES] for _ in runs]
    continued = set()
    for i in range(1, len(runs)):
        previous = runs[i-1][0]
        current, start, stop = runs[i]
        for j, side in enumerate(SIDES):
            if previous[j] != current[j]:
                continue
            if current[1-j] != previous[1-j] + 1:
                raise ValueError("Chapter continuations must be adjacent in the spine")
            first = next(s.paragraph_idx for pair in result.pairs[start:stop] for s in getattr(pair, side))
            # Retained material up to the next aligned paragraph stays with the preceding slice.
            bounds[i-1][j][1] = bounds[i][j][0] = first
            continued.add(i)
    number, title = 0, ""
    for i, (spines, start, stop) in enumerate(runs):
        if i not in continued:
            number += 1
        ch = _chapter(edition, spines, start, stop, number, bounds[i])
        if i in continued:
            ch["continues_previous"] = True
            ch["title"] = title
        else:
            title = ch["title"]
        yield ch


def reading_chapters(plan):
    """Keep editing and validation local to each slice, then typeset its chapter once."""
    chapters = []
    for part in plan["chapters"]:
        if not part.get("continues_previous"):
            chapters.append([])
        chapters[-1].append(part)
    return chapters


def draft_plan(edition: Edition) -> dict:
    chapters = list(_parts(edition))
    language = reading_language(edition.books[1])
    pages, candidates = [], []
    for side, book in zip(SIDES, edition.books):
        used = {ch[side] for ch in chapters}
        pages.extend(_page(book, side, sp, max(used), language) for sp in book.documents if sp not in used)
        candidates.extend([side, sp, p] for sp, p in sorted(book.campaigns))
    left, right = (book.meta for book in edition.books)
    return {
        "format": "bookalign.edition.v1", "inputs": edition.hashes.copy(),
        "metadata": {"title": left["title"], "translated_title": right["title"],
                     "author": left["author"], "translator": "", "annotator": "",
                     "subtitle": ui_text(language, "双语对照"), "edition_note": ""},
        "chapters": chapters, "pages": pages, "archive_candidates": candidates, "archive": [],
        "restored_references": [{"side": side, **item} for side, book in zip(SIDES, edition.books)
                                for item in book.restored_references],
    }


def _valid_row(row):
    return (isinstance(row, list) and len(row) == 2 and any(row)
            and all(isinstance(ids, list) and all(type(p) is int for p in ids) for ids in row))


def _row_offsets(rows):
    """Keep protected rows anchored on both queues, even if one side is empty."""
    offsets = {}
    source = target = 0
    for row in rows:
        if not _valid_row(row):
            raise ValueError("Each row must contain two ordered lists of paragraph indices")
        offsets[tuple(map(tuple, row))] = (source, target)
        source += len(row[0])
        target += len(row[1])
    return offsets


def row_layout(chapter):
    """Bind optional typography and plain-text editorial notes to exact paragraph groups."""
    changes = {}
    layout = chapter.get("layout", [])
    if not isinstance(layout, list):
        raise ValueError("Expected a list of reading layout entries")
    for item in layout:
        if not isinstance(item, dict) or not _valid_row(item.get("row")):
            raise ValueError("Supply the exact reading group for every layout entry")
        row = item["row"]
        kind, note = item.get("style", ""), item.get("note", "")
        join = item.get("join", {})
        if (not isinstance(join, dict) or set(join).difference(SIDES)
                or any(not isinstance(ids, list) or not ids
                       or any(type(p) is not int or p not in row[SIDES.index(side)][1:] for p in ids)
                       or len(ids) != len(set(ids))
                       for side, ids in join.items())):
            raise ValueError("Run-in paragraphs must follow another paragraph in this group")
        if (row not in chapter["rows"] or row in chapter["breaks"] or row in chapter["headings"]
                or kind not in ("", "title", "verse") or not isinstance(note, str)
                or (not kind and not note.strip() and not join)):
            raise ValueError("Invalid or stale reading layout")
        if kind == "title" and (row != chapter["rows"][0] or not all(row)):
            raise ValueError("A chapter title must be the opening bilingual group")
        key = tuple(map(tuple, row))
        if key in changes:
            raise ValueError("Duplicate reading layout")
        changes[key] = kind, note.strip(), join
    return changes


def validate_plan(edition: Edition, plan: dict):
    """Trust neither plan metadata about protection nor model suggestions."""
    expected = draft_plan(edition)
    if plan["format"] != expected["format"] or plan["inputs"] != expected["inputs"]:
        raise ValueError("Stale plan or changed input files")
    if plan.get("restored_references", []) != expected["restored_references"]:
        raise ValueError("Restored note references changed")
    if not all(isinstance(v, str) for v in plan["metadata"].values()) or not plan["metadata"]["title"].strip():
        raise ValueError("Supply a nonempty title and text metadata")
    if len(expected["chapters"]) != len(plan["chapters"]):
        raise ValueError("Missing or extra chapters")
    archived = set()
    for item in plan["archive"]:
        if item not in expected["archive_candidates"] or tuple(item) in archived:
            raise ValueError("Only explicitly selected duplicate promotional blocks may be archived")
        archived.add(tuple(item))
    jobs = defaultdict(set)
    for pair in edition.result.pairs:
        for side in SIDES:
            for unit in getattr(pair, side):
                jobs[side, unit.chapter_idx, unit.paragraph_idx].add(pair.job_id)
    for ch, original in zip(plan["chapters"], expected["chapters"]):
        if ch.get("continues_previous") is not original.get("continues_previous"):
            raise ValueError("Chapter continuation changed")
        if any(ch[k] != original[k] for k in (*SIDES, "locked", "headings", "breaks")):
            raise ValueError("Chapter mapping or protected rows changed")
        if not ch["title"].strip() or (original["headings"] and ch["title"] != original["title"]):
            raise ValueError("Missing or changed original chapter title")
        old = _row_offsets(original["rows"])
        new = _row_offsets(ch["rows"])
        layout = row_layout(ch)
        if any((side, ch[side], p) in archived for group in layout
               for side, ids in zip(SIDES, group) for p in ids):
            raise ValueError("Cannot apply reading layout to an archived group")
        for side, key in enumerate(SIDES):
            if ([p for row in original["rows"] for p in row[side]] !=
                    [p for row in ch["rows"] for p in row[side]]):
                raise ValueError(f"Changed {key} coverage or paragraph order")
        for row in ch["rows"]:
            if len({job for side, ids in zip(SIDES, row) for p in ids for job in jobs[side, ch[side], p]}) > 1:
                raise ValueError("A reading group cannot cross an alignment job boundary")
        for row in original["locked"] + original["headings"] + original["breaks"]:
            key = tuple(map(tuple, row))
            if old[key] != new.get(key) or any((side, ch[side], p) in archived
                                               for side, ids in zip(SIDES, row) for p in ids):
                raise ValueError("Edit crosses a lock, chapter heading or scene break")
    pages = {(p["side"], p["spine"]): p["role"] for p in expected["pages"]}
    for page in plan["pages"]:
        role = pages.pop((page["side"], page["spine"]), None)
        if (not role or not page["title"].strip()
                or page["role"] not in (("notes",) if role == "notes" else ("appendix", "reference"))):
            raise ValueError("Invalid or repeated supplementary page")
    if pages:
        raise ValueError("Missing supplementary pages")
