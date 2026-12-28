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
                                   "agreement_probability", "alternative_path")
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
        **{k: report[k] for k in ("alignment_sha256", "stride", "candidates", "locked_pairs")},
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    encoded = encoded.replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")
    page = Path(__file__).with_name("review_template.html").read_text(encoding="utf-8")
    logic = Path(__file__).with_name("review_patch.js").read_text(encoding="utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(page.replace("__REVIEW_LOGIC__", logic).replace("__REVIEW_DATA__", encoded),
                      encoding="utf-8")
