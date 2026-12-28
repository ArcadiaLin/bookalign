"""Bounded decisions over anonymous features. No book strings enter the request."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
import re

from bookalign.decisions import Query
from bookalign.editorial import Edition, SIDES, PAUSE, validate_plan
from bookalign.epub.structure import plain, tag

_PARAGRAPH = {
    "pair": "Two adjacent one-sided rows correspond. Group them together.",
    "previous": "Part of the preceding unit, such as a reporting clause or a missing counterpart.",
    "next": "Part of the following unit.",
    "pause": "An intentional pause. Check nearby repeated punctuation on both sides.",
    "archive": "Repeated promotion. Set aside for human review outside the narrative.",
    "keep": "Independent material. Keep in its original position.",
    "unclear": "Insufficient evidence for a structural decision.",
}
_SUPPLEMENT = {
    "appendix": "Read after the main work, e.g. commentary, postscript, chronology.",
    "reference": "Keep accessible in edition materials, e.g. short publication or credit notice.",
    "unclear": "Cannot determine an appropriate placement.",
}


def _features(book, sp, ids):
    nodes = [book.blocks[sp][i] for i in ids]
    strings = [plain(n) for n in nodes]
    return {
        "paragraphs": len(nodes),
        "characters": sum(map(len, strings)),
        "note_references": sum(n in book.markers for root in nodes for n in root.iterdescendants()),
        "pause_lines": sum(bool(PAUSE.fullmatch(s)) for s in strings),
        "opens_quote": sum(s.startswith(("「", "『", "‘", "“", '"')) for s in strings),
        "starts_speech_attribution": any(re.match(r"^と[、は声言誇答叫訊聞笑呟囁思]", s) for s in strings),
        "duplicate_promotion": any((sp, i) in book.campaigns for i in ids),
    }


def _gaps(edition, plan):
    retained = [{(s.chapter_idx, s.paragraph_idx) for s in getattr(edition.result, f"retained_{side}_segments")}
                for side in SIDES]
    for number, ch in enumerate(plan["chapters"], 1):
        rows = ch["rows"]
        spines = [ch[side] for side in SIDES]

        def shape(row):
            return [_features(book, sp, ids) for book, sp, ids in zip(edition.books, spines, row)]

        def caption(row):
            return all((sp, p) in book.captions for book, sp, ids in zip(edition.books, spines, row) for p in ids)

        skip = -1
        for i, row in enumerate(rows):
            if i == skip or all(row) or row in ch["locked"] or caption(row):
                continue
            stop = i + 1
            if (stop < len(rows) and not all(rows[stop]) and rows[stop] not in ch["locked"]
                    and not caption(rows[stop]) and bool(row[0]) != bool(rows[stop][0])):
                skip = stop
                stop += 1
            neighbors = rows[max(0, i - 2):i] + rows[stop:stop + 2]
            features = {
                "gap": [shape(x) for x in rows[i:stop]],
                "formerly_retained": any((sp, p) in keep for x in rows[i:stop]
                                         for keep, sp, ids in zip(retained, spines, x) for p in ids),
                "before": shape(rows[i-1]) if i else None,
                "after": shape(rows[stop]) if stop < len(rows) else None,
                "nearby_pauses": [sum(bool(PAUSE.fullmatch(plain(book.blocks[sp][p])))
                                      for x in neighbors for p in x[j])
                                  for j, (book, sp) in enumerate(zip(edition.books, spines))],
            }
            yield {"chapter": number, "rows": rows[i:stop]}, features


def _supplements(edition, plan):
    for page in plan["pages"]:
        side, sp = page["side"], page["spine"]
        book = edition.books[SIDES.index(side)]
        nodes = list(book.blocks[sp].values())
        if (page["role"] != "appendix" or not nodes or any(s == sp for s, _ in book.campaigns)):
            continue
        texts = [plain(n) for n in nodes]
        yield {"side": side, "spine": sp}, {
            "paragraphs": len(texts), "characters": sum(map(len, texts)),
            "images": len(book.images(sp)),
            "heading": tag(nodes[0]) in {"h1", "h2"} or len(texts[0]) < 20,
            "signed": any("btm" in n.get("class", "").split() for n in nodes),
            "date_lines": sum(bool(re.search(r"[一二三四五六七八九十〇0-9０-９]年", t)) for t in texts),
            "mentions_publication": any(re.search(r"刊行|出版|ISBN", t) for t in texts),
        }


def _batch(kind, batch):
    if kind == "gap":
        instructions = ("Each row is [original, translation]. Decide how to typeset this unmatched block. "
                        "Use pair only for two complementary gap rows. A footnote count is not a heading. "
                        "Use unclear if these counts cannot justify a decision.")
        options = _PARAGRAPH
    else:
        instructions = "Choose the placement of this unpaired document following the last chapter."
        options = _SUPPLEMENT
    states, questions = {}, {}
    for i, (_, features) in enumerate(batch):
        key = f"item{i+1}"
        states[key] = features
        questions[key] = {"type": "choice", "instructions": f"For {key} only. {instructions}", "criteria": options}
    return Query(states, questions, f"edition_{kind}", ())


def review_structure(edition: Edition, plan: dict, session=None) -> dict:
    """One small batch per decision type. Attach advice, never mutate the reading order."""
    cases = []
    for kind, generate in [("supplement", _supplements), ("gap", _gaps)]:
        items = list(generate(edition, plan))
        for start in range(0, len(items), 6):
            batch = items[start:start + 6]
            query = _batch(kind, batch)
            reply = session.ask(query) if session else {"reason": "offline"}
            for key, (location, features) in zip(query.questions, batch):
                case = {"kind": kind, **location, "features": features, "status": "review"}
                if "answers" in reply:
                    answer = reply["answers"][key]
                    case.update(choice=answer["choice"], probabilities=answer["probabilities"],
                                origin=reply["origin"], cache_key=reply["key"])
                    if proposal := _propose(plan, case):
                        case.update(proposal=proposal, accept=False)
                else:
                    case["reason"] = reply["reason"]
                cases.append(case)
    return {"cases": cases, "counts": dict(Counter(c["kind"] for c in cases)),
            "usage": session.summary() if session else {"mode": "off", "requests": 0}}


def _propose(plan, case):
    """Convert only non-destructive decisions into a bounded editable change."""
    choice = case["choice"]
    if case["kind"] == "supplement":
        if choice in ("appendix", "reference"):
            page = next((p for p in plan["pages"]
                         if (p["side"], p["spine"]) == (case["side"], case["spine"])), None)
            if page and page["role"] != choice:
                return {"before": page["role"], "after": choice}
        return None
    if case["kind"] != "gap" or choice not in ("pair", "previous", "next"):
        return None
    ch = plan["chapters"][case["chapter"] - 1]
    rows, gap = ch["rows"], case["rows"]
    if not gap or gap[0] not in rows or any(all(row) for row in gap):
        return None
    i = rows.index(gap[0])
    if rows[i:i+len(gap)] != gap:
        return None
    if choice == "pair" and len(gap) == 2:
        before = gap
    elif choice in ("previous", "next") and len(gap) == 1:
        j = i - 1 if choice == "previous" else i + 1
        if not 0 <= j < len(rows) or not all(rows[j]):
            return None
        before = rows[min(i, j):max(i, j)+1]
    else:
        return None
    after = [[p for row in before for p in row[side]] for side in (0, 1)]
    if not all(after) or any(row in ch["locked"] + ch["headings"] + ch["breaks"] for row in before):
        return None
    return {"before": before, "after": [after]}


def apply_confirmed(edition: Edition, plan: dict) -> tuple[dict, list]:
    """Replay explicit approvals against the current rows. Never trust an edited replacement."""
    validate_plan(edition, plan)
    selected = [c for c in plan.get("review", {}).get("cases", []) if c.get("accept") is True]
    if not selected:
        return plan, []
    edited, applied = deepcopy(plan), []
    for case in selected:
        proposal = _propose(edited, case)
        if not proposal or proposal != case.get("proposal"):
            raise ValueError("Stale or conflicting edition proposal")
        if case["kind"] == "supplement":
            location = {"side": case["side"], "spine": case["spine"]}
            page = next(p for p in edited["pages"] if (p["side"], p["spine"]) == (case["side"], case["spine"]))
            page["role"] = proposal["after"]
        else:
            location = {"chapter": case["chapter"]}
            rows = edited["chapters"][case["chapter"] - 1]["rows"]
            start = rows.index(proposal["before"][0])
            rows[start:start + len(proposal["before"])] = proposal["after"]
        applied.append({**location, "choice": case["choice"], **proposal})
    validate_plan(edition, edited)
    return edited, applied
