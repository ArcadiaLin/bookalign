"""Build a bilingual EPUB with explicit intermediate artifacts."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from _bootstrap import ensure_skill_root

ensure_skill_root()

from align.bertalign_adapter import BertalignAdapter  # noqa: E402
from align.length import CPU_ALIGNERS, LengthAligner  # noqa: E402
from epub.audit import audit_epub  # noqa: E402
from production import run_bilingual_production, write_json  # noqa: E402
from review import write_review_artifacts  # noqa: E402
from alignment_json import load_alignment_result  # noqa: E402
import service  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run a controlled Bookalign production workflow with persisted artifacts. "
            "Outputs extractions, slice manifest, alignment JSON, diagnostics, review HTML, and the final EPUB."
        ),
    )
    parser.add_argument("--source-epub", required=True, help="Source/original EPUB path.")
    parser.add_argument("--target-epub", required=True, help="Target/translation EPUB path.")
    parser.add_argument("--artifacts-dir", required=True, help="Output artifact directory.")
    parser.add_argument(
        "--allow-partial", action="store_true",
        help="Permit unselected body paragraphs and write preview.epub for partial plans.",
    )
    parser.add_argument("--compact", action="store_true",
                        help="Print counts and paths only. Keep detailed coverage in the report.")
    parser.add_argument("--source-lang", default="ja", help="Source language code. Default: ja")
    parser.add_argument("--target-lang", default="zh", help="Target language code. Default: zh")
    parser.add_argument("--aligner", choices=("bertalign", *CPU_ALIGNERS), default="bertalign")
    parser.add_argument(
        "--slice-plan-json",
        type=Path,
        help="Optional JSON file describing explicit chapter mappings and paragraph slice ranges.",
    )
    parser.add_argument(
        "--alignment-json-input",
        type=Path,
        help="Reuse an existing alignment JSON and skip alignment.",
    )
    parser.add_argument(
        "--builder-mode",
        default="source_layout",
        choices=("simple", "source_layout"),
        help='EPUB builder mode. Default: "source_layout".',
    )
    parser.add_argument(
        "--writeback-mode",
        default="paragraph",
        choices=("paragraph", "inline"),
        help='Source-layout writeback strategy. Default: "paragraph".',
    )
    parser.add_argument(
        "--layout-direction",
        default="horizontal",
        choices=("horizontal", "source"),
        help='Reading direction for source-layout output. Default: "horizontal".',
    )
    parser.add_argument(
        "--model-name",
        default="sentence-transformers/LaBSE",
        help="SentenceTransformer model name or local path. Default: sentence-transformers/LaBSE",
    )
    parser.add_argument(
        "--model-backend",
        default="local",
        choices=("local", "hf_inference"),
        help='Alignment backend. Default: "local".',
    )
    parser.add_argument("--device", default="cuda", help='Torch device. Default: "cuda".')
    parser.add_argument(
        "--emit-translation-metadata",
        action="store_true",
        help="Emit debug metadata attributes on injected translation blocks.",
    )
    parser.add_argument(
        "--disable-vertical-punctuation-normalization",
        action="store_true",
        help="Keep vertical-form punctuation in target text.",
    )
    parser.add_argument(
        "--exclude-note-appendix",
        action="store_true",
        help="Do not append retained target notes into a dedicated appendix document.",
    )
    parser.add_argument(
        "--exclude-extra-target-appendix",
        action="store_true",
        help="Do not append non-note retained target content into a dedicated appendix document.",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if (args.slice_plan_json is None) == (args.alignment_json_input is None):
        parser.error("Choose exactly one of --slice-plan-json and --alignment-json-input")
    slice_plan = None
    if args.slice_plan_json is not None:
        slice_plan = json.loads(args.slice_plan_json.read_text(encoding="utf-8"))

    aligner = None
    if args.alignment_json_input is None and args.aligner != "bertalign":
        if args.model_backend != "local":
            raise SystemExit("Length alignment is local only")
        aligner = LengthAligner.from_name(args.aligner)
    elif args.alignment_json_input is None:
        aligner = BertalignAdapter(
            model_name=args.model_name,
            model_backend=args.model_backend,
            device=args.device,
            src_lang=args.source_lang,
            tgt_lang=args.target_lang,
        )

    outputs = run_bilingual_production(
        source_epub_path=Path(args.source_epub),
        target_epub_path=Path(args.target_epub),
        artifacts_dir=Path(args.artifacts_dir),
        source_lang=args.source_lang,
        target_lang=args.target_lang,
        aligner=aligner,
        slice_plan=slice_plan,
        slice_plan_path=args.slice_plan_json,
        allow_partial=args.allow_partial,
        alignment_json_input_path=args.alignment_json_input,
        builder_mode=args.builder_mode,
        writeback_mode=args.writeback_mode,
        layout_direction=args.layout_direction,
        emit_translation_metadata=args.emit_translation_metadata,
        normalize_vertical_punctuation=not args.disable_vertical_punctuation_normalization,
        include_note_appendix=not args.exclude_note_appendix,
        include_extra_target_appendix=not args.exclude_extra_target_appendix,
    )

    directory = Path(args.artifacts_dir)
    alignment_path = Path(outputs["alignment_json"])
    queue_json, queue_html = directory / "review_queue.json", directory / "review_queue.html"
    try:
        alignment, queue = write_review_artifacts(alignment_path, queue_json, queue_html)
    except ValueError as error:
        # A legacy file may contain pairs crossing chapter boundaries. Preserve
        # its build and diagnostics without claiming to have reviewed it.
        alignment = load_alignment_result(alignment_path)
        outputs["review"] = {"available": False, "reason": str(error)}
    else:
        outputs["review_queue_json"] = str(queue_json)
        outputs["review_queue_html"] = str(queue_html)
        outputs["review"] = {
            "available": True, "windows": len(queue["windows"]), "locked_pairs": queue["locked_pairs"],
            "planned_requests": queue["planned_requests"], "planned_questions": queue["planned_questions"],
            "requests": queue["usage"]["requests"],
        }
    stats = service.get_alignment_summary(alignment)
    stats["inspection"] = service.inspect_alignment(alignment)
    stats["slice_coverage"] = outputs["slice_coverage"]
    stats["review"] = outputs["review"]
    audit = audit_epub(outputs["output_epub"])
    outputs["epub_audit_json"] = str(write_json(directory / "epub_audit.json", audit))
    outputs["epub_issues"] = audit["counts"]
    outputs["alignment_report_json"] = str(write_json(directory / "alignment_report.json", stats))
    service.export_review_html(alignment, directory / "review.html")
    if args.compact:
        outputs["complete"] = outputs.pop("slice_coverage")["complete"]
        outputs["pair_count"] = stats["pair_count"]
    print(json.dumps(outputs, ensure_ascii=False, indent=None if args.compact else 2))


if __name__ == "__main__":
    main()
