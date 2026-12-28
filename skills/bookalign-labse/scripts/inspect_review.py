"""Read a bounded excerpt from a local queue. This command never runs a model."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from _bootstrap import ensure_skill_root

ensure_skill_root()

from alignment_json import load_alignment_snapshot  # noqa: E402


def inspect_queue(source: Path, report_path: Path, *, window_id: str | None = None,
                  offset: int = 0, limit: int = 1, max_chars: int = 1200, flags_only: bool = False,
                  below_agreement: float | None = None, chapters_only: bool = False) -> dict:
    if offset < 0 or not 1 <= limit <= 5 or not 0 <= max_chars <= 4096:
        raise ValueError("Expected offset >= 0, limit 1–5 and max-chars 0–4096")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    alignment, identity = load_alignment_snapshot(source)
    if report.get("version") != 1 or report.get("alignment_sha256") != identity:
        raise ValueError("Review belongs to a different alignment. Regenerate the queue.")
    proof = report.get("mode") == "proofread"
    extras = {}
    if proof:
        extras = {key: report[key] for key in ("selection", "chapter_counts", "coverage", "level", "scope", "focus")}
        extras["follow_drift"] = report.get("follow_drift", False)
    if chapters_only:
        if not proof or window_id or flags_only or below_agreement is not None:
            raise ValueError("Use --chapters-only alone with a proofread report")
        blocks = report["chapters"]
        return {"total": len(blocks), **extras, "chapters": [
            {k: v for k, v in b.items() if k not in ("checks", "focus", "unselected", "expanded")}
            | {"expanded_batches": len(b.get("expanded", []))}
            for b in blocks[offset:offset + limit]
        ]}
    items = sorted(report["windows"], key=lambda w: w["rank"])
    if below_agreement is not None:
        if report.get("mode") not in ("audit", "cascade", "proofread") or not 0 < below_agreement <= 1 or flags_only:
            raise ValueError("Use --below-agreement in (0, 1] alone with an audit, cascade or proofread report")
        score = "minimum_row_probability" if proof else "agreement_probability"
        extras["unscored"] = sum(score not in w for w in items)
        items = [w for w in items if w.get(score, 1) < below_agreement]
        items.sort(key=lambda w: w[score])
    if flags_only:
        items = [w for w in items if w["status"] in ("flag", "suggest") or "alternative_path" in w]
    if window_id:
        selected = [w for w in items if w["id"] == window_id]
        if len(selected) != 1:
            raise ValueError("Unknown or repeated window ID")
    else:
        selected = items[offset:offset + limit]
    rows = []
    for item in selected:
        start, stop = item["pairs"]
        if not 0 <= start < stop <= len(alignment.pairs) or (not proof and stop - start > 32):
            raise ValueError("Invalid review window")
        row = {k: item[k] for k in ("id", "rank", "pairs", "reasons", "status", "reason", "candidates",
                                    "suggested_path", "valid_probability", "weakest_choice",
                                    "agreement_probability", "alternative_path", "minimum_row_probability") if k in item}
        if proof:
            row["turns"] = len(item["trace"])
            if row["turns"]:
                row["stop"] = item["trace"][-1]["stop"]
            if stop - start > 32:
                # Keep the agent context bounded even for very long drifts.
                for field in ("candidates", "suggested_path", "alternative_path"):
                    row.pop(field, None)
                row["paths_in_report"] = True
        if "reason" in item.get("followup", {}):
            row["followup_reason"] = item["followup"]["reason"]
        if max_chars:
            group = alignment.pairs[start:stop]
            sides = {name: [s.text for p in group for s in getattr(p, name)] for name in ("source", "target")}
            total = sum(len(texts) for texts in sides.values())
            budget = max_chars // max(1, total)
            row["truncated"] = total > 64 or any(len(t) > budget for texts in sides.values() for t in texts)
            if total <= 64 and budget:
                row.update({name: [text[:budget] for text in texts] for name, texts in sides.items()})
        rows.append(row)
    return {"total": len(items), **extras, "windows": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("alignment", type=Path)
    parser.add_argument("report", type=Path)
    select = parser.add_mutually_exclusive_group()
    select.add_argument("--window", help="One window ID from this report")
    select.add_argument("--offset", type=int, default=0, help="Skip N windows in priority order")
    parser.add_argument("--limit", type=int, default=1, help="Read at most 5 windows")
    parser.add_argument("--max-chars", type=int, default=1200, help="Per-window text budget, 0 for metadata only")
    model = parser.add_mutually_exclusive_group()
    model.add_argument("--flags-only", action="store_true", help="Only disagreements, suggestions and alternatives")
    model.add_argument("--below-agreement", type=float, help="Audit, cascade or proofread. Show lowest agreement first")
    model.add_argument("--chapters-only", action="store_true", help="Proofread chapter decisions without any text")
    args = parser.parse_args()
    try:
        result = inspect_queue(args.alignment, args.report, window_id=args.window,
                               offset=args.offset, limit=args.limit, max_chars=args.max_chars,
                               flags_only=args.flags_only, below_agreement=args.below_agreement,
                               chapters_only=args.chapters_only)
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
