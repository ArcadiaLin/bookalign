"""Compare an actual slice plan with the two inventories, before model alignment."""

from __future__ import annotations

from collections import Counter, defaultdict
from statistics import median

from bookalign.chapters import _heading_anchors, chapter_number, standalone_chapter_number
from bookalign.slices import _prepare

SIDES = ("source", "target")


class _Book:
    def __init__(self, view, notes):
        from bookalign.plan import _chapters

        self.chapters = _chapters(view, "paragraph")
        self.ids = {ch.chapter_id: ch.spine_idx for ch in view.chapters}
        self.blocks = defaultdict(dict)
        self.printed = notes.printed if notes else set()
        for r in view.paragraph_segments:
            s = r.segment
            self.blocks[s.chapter_idx][s.paragraph_idx] = s
        numbers = {ch.spine_idx: chapter_number(ch) for ch in self.chapters}
        self.docs = {}
        for ch in view.chapters:
            sp = ch.spine_idx
            blocks = self.blocks[sp]
            headings = [[p, n] for p, s in blocks.items() if s.paratext_kind == "chapter_heading"
                        and (n := standalone_chapter_number(s.text)) is not None]
            self.docs[sp] = {
                "spine": sp, "paragraphs": len(blocks), "body": ch.alignment_paragraph_count,
                "paratext": ch.is_paratext, "number": numbers.get(sp), "headings": headings,
                "notes": sum(s.paratext_kind == "note_body" or (sp, p) in self.printed for p, s in blocks.items()),
            }

    def describe(self, selection):
        # Count a paragraph once, even for a sentence job. Resolve the actual slice,
        # ignoring all hints (flags, previews, counts and unmatched) saved in the plan.
        sp = self.ids[selection.spec["chapter_id"]]
        blocks = self.blocks[sp]
        lo = selection.spec.get("start_para")
        hi = selection.spec.get("end_para")
        ids = [p for p in blocks if (lo is None or p >= lo) and (hi is None or p <= hi)]
        body = sorted({s.paragraph_idx for s in selection.body})
        omitted = [p for p in ids if blocks[p].alignment_role == "align" and blocks[p].is_note_like
                   and selection.spec.get("exclude_note_like") and (sp, p) not in self.printed]
        retained = {s.paragraph_idx for s in selection.retained}
        return {
            "range": [sp, ids[0], ids[-1]], "body": len(body),
            "characters": sum(len(blocks[p].text.strip()) for p in body),
            "printed": [p for p in body if (sp, p) in self.printed], "excluded_prose": omitted,
            "retained_notes": [p for p in ids if p in retained and blocks[p].paratext_kind == "note_body"],
        }


def _finding(code, priority, rows=(), *, locations=None, **evidence):
    where = locations if locations is not None else {
        side: [row[side]["range"] for row in rows if side in row] for side in SIDES
    }
    return {"code": code, "priority": priority, "jobs": [r["index"] for r in rows],
            **where, "evidence": evidence}


def _notes(side, scan):
    if scan is None:
        return
    groups = defaultdict(list)
    for problem in scan.problems:
        code = problem["code"]
        at = problem.get("at", [])
        if code == "printed_gap":
            yield _finding(code, "review", locations={side: [at, problem["after_ruby_in"]]},
                           between=problem["between"])
        else:
            groups[code, at[0] if at else None].append(at)
    for (code, _), locations in groups.items():
        yield _finding(code, "high", locations={side: [p for p in locations if p]}, count=len(locations))


def _gaps(side, book, coverage, rows):
    selected = {r[side]["range"][0] for r in rows if side in r}
    kept = {(r[side]["range"][0], p) for r in rows if side in r for p in r[side]["retained_notes"]}
    notes = [[sp, p] for sp, blocks in book.blocks.items() for p, s in blocks.items()
             if s.paratext_kind == "note_body" and (sp, p) not in kept]
    if notes:
        yield _finding("notes_omitted", "high", locations={side: notes}, count=len(notes))
    matched = [r[side]["range"][0] for r in rows if all(k in r for k in SIDES)]
    numbers = [sp for sp, doc in book.docs.items() if doc["number"] is not None]
    first, last = (min(matched), max(matched)) if matched else (None, None)
    groups = defaultdict(list)
    for gap in coverage["unselected_body"]:
        sp = gap["spine"] = book.ids[gap.pop("chapter_id")]
        doc = book.docs[sp]
        if sp in selected:
            kind = "partial_slice"
        elif doc["paratext"] or (doc["number"] is None and matched and
                                (sp < first or sp > last or (numbers and sp < numbers[0] and doc["body"] <= 4))):
            kind = "unselected_edge"
        else:
            kind = "unselected_body"
        groups[kind].append([sp, gap["start_para"], gap["end_para"]])
    for code, locations in groups.items():
        yield _finding(code, "review" if code == "unselected_edge" else "high",
                       locations={side: locations}, paragraphs=sum(b - a + 1 for _, a, b in locations))


def _headings(books, rows):
    for side, other in (SIDES, SIDES[::-1]):
        book = books[side]
        # Work only within an unambiguous run. Collections can restart their numbering.
        def runs(view):
            numbers = [d["number"] for d in view.docs.values() if d["number"] is not None]
            return numbers if numbers == sorted(set(numbers)) else []

        own, opposite = runs(book), runs(books[other])
        for doc in book.docs.values():
            sp, n = doc["spine"], doc["number"]
            if n is not None and n in own and n not in opposite and n - 1 in opposite and n + 1 in opposite:
                yield _finding("number_gap", "review", locations={side: [[sp]]}, number=n, missing_on=other)
            headings = doc["headings"]
            if headings and n is not None and n != headings[0][1] and headings[0][0] > 0:
                headings = [[-1, n], *headings]  # A document title can precede its first physical paragraph.
            if len(headings) < 2:
                continue
            # A table of contents can contain many heading-like labels without prose.
            body = [p for p, s in book.blocks[sp].items() if s.alignment_role == "align"]
            boundaries = [p for (previous, _), (p, _) in zip(headings, headings[1:])
                          if body and body[-1] > p and any(previous < q < p for q in body)]
            if boundaries:
                crossing = [r for r in rows if side in r and r[side]["range"][0] == sp
                            and any(r[side]["range"][1] < p <= r[side]["range"][2] for p in boundaries)]
                yield _finding("multiple_chapters", "high" if crossing else "info", crossing,
                               locations={side: [[sp, p] for p in boundaries]}, headings=headings)


def _continuations(seams, rows):
    for seam in seams:
        split = seam["split_side"]
        single = "target" if split == "source" else "source"
        sp, a, b = seam["whole"], seam["first"], seam["second"]
        parts = [r for r in rows if all(k in r for k in SIDES) and r[single]["range"][0] == sp
                 and r[split]["range"][0] in (a, b)]
        boundary = seam.get("boundary")
        applied = (len(parts) == 2 and boundary is not None
                   and parts[0][split]["range"][0] == a and parts[1][split]["range"][0] == b
                   and parts[0][single]["range"][2] + 1 == parts[1][single]["range"][1] == boundary)
        retained = [r for r in rows if split in r and single not in r and r[split]["range"][0] == b]
        if seam["status"] == "supported":
            code, priority = ("split_applied", "info") if applied else ("split_conflict", "high")
        elif applied:
            code, priority = "split_manual", "info"
        elif retained and sum(r[split]["body"] for r in retained) == seam["second_body"]:
            code, priority = "middle_retained", "info"
            parts += retained
        else:
            code, priority = "split_uncertain", "review"
        if boundary is None:
            where = {single: [[sp]], split: [[a], [b]]}
        else:
            where = {single: [[sp, seam["previous"]], [sp, boundary]],
                     split: [[a, seam["first_end"]], [b, seam["second_start"]]]}
        assigned = any(split in row and row[split]["range"][0] == b for row in rows)
        yield _finding(code, priority, parts, locations=where, **seam, applied=applied, assigned=assigned)


def _conflict(row, books, anchors):
    if not all(k in row for k in SIDES):
        return None
    parts = [row[k] for k in SIDES]
    spines = [part["range"][0] for part in parts]
    if any(part["printed"] for part in parts):
        return _finding("notes_as_body", "high", [row], **{
            f"{k}_notes": row[k]["printed"] for k in SIDES
        })
    if any(part["excluded_prose"] for part in parts):
        return _finding("prose_as_notes", "high", [row], **{
            f"{k}_excluded": row[k]["excluded_prose"] for k in SIDES
        })
    if not all(part["body"] for part in parts):
        return _finding("empty_pair", "high", [row])
    for i, side in enumerate(SIDES):
        sp, other = spines[i], spines[1-i]
        expected = anchors[side].get(sp)
        if expected is not None and expected != other and parts[i]["range"][1] == 0:
            return _finding("chapter_conflict", "high", [row], number=books[side].docs[sp]["number"],
                            expected_side=SIDES[1-i], expected_spine=expected)
    is_extra = [books[k].docs[sp]["paratext"] for k, sp in zip(SIDES, spines)]
    if is_extra[0] != is_extra[1]:
        return _finding("paratext_pair", "review", [row])
    return None


def _compare(books, rows):
    left, right = [b.chapters for b in books.values()]
    anchors = _heading_anchors(left, right)[0]
    source = {left[i].spine_idx: right[j].spine_idx for i, j in anchors.items()}
    expected = {"source": source, "target": {j: i for i, j in source.items()}}
    comparable, ratios = [], []
    for row in rows:
        if conflict := _conflict(row, books, expected):
            yield conflict
        elif all(k in row for k in SIDES):
            counts = [row[k]["body"] for k in SIDES]
            sizes = [row[k]["characters"] for k in SIDES]
            ratio = sizes[1] / sizes[0] if min(counts) >= 6 and min(sizes) >= 200 else None
            if ratio:
                ratios.append(ratio)
            comparable.append((row, counts, sizes, ratio))

    # Compare the two languages only against other substantial jobs in this book.
    baseline = median(ratios) if len(ratios) >= 3 else None
    for row, counts, sizes, ratio in comparable:
        if ratio and baseline and max(ratio / baseline, baseline / ratio) >= 1.7:
            yield _finding("length_outlier", "review", [row], ratio=round(ratio, 4),
                           median=round(baseline, 4), sample=len(ratios), characters=sizes)
        elif max(counts) >= 6 and max(counts) > 2 * min(counts):
            yield _finding("uneven_counts", "review", [row], paragraphs=counts)
        elif max(counts) <= 4 and min(sizes) <= 40 and max(sizes) >= 80 and max(sizes) > 4 * min(sizes):
            yield _finding("short_pair", "review", [row], characters=sizes)


def diagnose_plan(source, target, plan, *, scans=None, seams=None, granularity="paragraph", session=None):
    """Report only numeric locations and controlled labels. Do not change the supplied plan."""
    from bookalign.diagnostic_review import review_findings

    selections, coverage = _prepare(source, target, plan, granularity, allow_empty=True)
    if seams is None:
        from bookalign.plan import _proposal

        seams = _proposal(source, target)[1]
    scans = scans or {}
    books = {k: _Book(view, scans.get(k)) for k, view in zip(SIDES, (source, target))}
    rows = [{"index": i, **{k: books[k].describe(s) for k, s in zip(SIDES, (a, b)) if s is not None}}
            for i, (_, _, a, b, _) in enumerate(selections, 1)]
    findings = []
    for side, book in books.items():
        findings.extend(_notes(side, scans.get(side)))
        findings.extend(_gaps(side, book, coverage[side], rows))
    findings.extend(_headings(books, rows))
    seams_checked = list(_continuations(seams, rows))
    findings.extend(seams_checked)
    covered = {i for f in seams_checked if f["code"] != "split_applied" for i in f["jobs"]}
    for finding in _compare(books, rows):
        if finding["code"] in ("length_outlier", "uneven_counts", "short_pair") and covered.intersection(finding["jobs"]):
            continue  # The unsplit chapter already explains this size discrepancy.
        findings.append(finding)
    counts = [sum(d["body"] > 0 for d in book.docs.values()) for book in books.values()]
    uneven = sum(f["code"] in ("uneven_counts", "length_outlier") for f in findings)
    paired = sum(all(k in r for k in SIDES) for r in rows)
    fragmented = (min(counts) >= 3 and max(counts) >= min(counts) * 3) or (uneven >= 4 and 2 * uneven >= paired)
    if not paired:
        findings.insert(0, _finding("no_pairs", "high"))
    if fragmented:
        findings.insert(0, _finding("fragmented", "high", documents=counts, paired=paired, uneven=uneven))
    findings.sort(key=lambda f: ("high", "review", "info").index(f["priority"]))
    review = review_findings(findings, books, session, fragmented=fragmented)
    return {
        "version": 1, "coverage": coverage, "jobs": rows,
        "documents": {side: list(book.docs.values()) for side, book in books.items()},
        "notes": {k: scan.counts if (scan := scans.get(k)) else None for k in SIDES},
        "counts": dict(Counter(f["priority"] for f in findings)), "findings": findings, **review,
    }
