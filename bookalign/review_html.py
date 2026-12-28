"""Embed a small reading window in a portable page with no external resources."""

from __future__ import annotations

import json
from pathlib import Path

from bookalign.models.types import AlignmentResult


def write_review_html(alignment: AlignmentResult, report: dict, output: Path) -> None:
    """Only the requested HTML contains text. Do not render untrusted EPUB markup."""
    windows = []
    for item in report["windows"]:
        start, stop = item["pairs"]
        group = alignment.pairs[start:stop]
        left = [s for p in group for s in p.source]
        right = [s for p in group for s in p.target]
        first = (left or right)[0]
        windows.append({
            **{k: item[k] for k in ("id", "pairs", "reasons", "candidates", "status")},
            **{k: item[k] for k in ("reason", "suggested_path", "valid_probability", "weakest_choice",
                                   "agreement_probability", "alternative_path", "minimum_row_probability", "trace")
               if k in item},
            **({"followup_reason": item["followup"]["reason"]} if "reason" in item.get("followup", {}) else {}),
            "side": "source" if left else "target",
            "spine": first.chapter_idx, "paragraph": first.paragraph_idx,
            "source": [s.text for s in left], "target": [s.text for s in right],
        })
    payload = {
        "version": 1, "windows": windows,
        "source_lang": alignment.source_lang, "target_lang": alignment.target_lang,
        **({"pair_range": report["pair_range"]} if "pair_range" in report else {}),
        "granularity": alignment.granularity,
        **{k: report[k] for k in ("alignment_sha256", "stride", "candidates", "locked_pairs") if k in report},
    }
    if report.get("mode") == "proofread":
        from bookalign.align.queues import build_queues
        from bookalign.proof_queries import samples

        chapters = [{k: v for k, v in c.items() if k not in ("checks", "focus")} for c in report["chapters"]]
        for chapter in chapters:
            if (chapter["status"] in ("agree", "bypassed") and report["scope"] != "chapters"
                    and not chapter["mostly_gaps"]):
                continue
            block = build_queues(alignment, *chapter["pairs"], report["level"])
            chapter["preview"] = {"source": samples(block.left), "target": samples(block.right)}
            preferred = chapter.get("comparison", {}).get("preferred_block")
            if preferred is not None and preferred != chapter["block"]:
                other = build_queues(alignment, *chapters[preferred]["pairs"], report["level"])
                chapter["preview"]["neighbor"] = samples(other.right)
        payload.update(kind="proofread", selection=report["selection"], coverage=report["coverage"],
                       scope=report["scope"], level=report["level"], focus=report["focus"],
                       follow_drift=report.get("follow_drift", False), chapters=chapters,
                       skipped=report["skipped"], inventory=report.get("inventory"))
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    encoded = encoded.replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")
    page = Path(__file__).with_name("review_template.html").read_text(encoding="utf-8")
    logic = Path(__file__).with_name("review_patch.js").read_text(encoding="utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(page.replace("__REVIEW_LOGIC__", logic).replace("__REVIEW_DATA__", encoded),
                      encoding="utf-8")
