"""High-level production workflow helpers for bilingual EPUB output."""

from __future__ import annotations

import json
from pathlib import Path

from slices import align_from_slice_plan, inspect_alignment, inspect_slice_plan
from alignment_json import load_alignment_result, save_alignment_result
from api import extract_book, load_epub, save_extraction_json
from epub.builder import build_bilingual_epub, build_bilingual_epub_on_source_layout
from models.types import AlignmentResult, BookExtraction
from output_paths import check_outputs


def build_bilingual_epub_from_alignment(
    *,
    alignment: AlignmentResult,
    source_extraction: BookExtraction,
    target_extraction: BookExtraction,
    output_path: str | Path,
    builder_mode: str = "source_layout",
    writeback_mode: str = "paragraph",
    layout_direction: str = "horizontal",
    emit_translation_metadata: bool = False,
    normalize_vertical_punctuation: bool = True,
    include_note_appendix: bool = True,
    include_extra_target_appendix: bool = True,
) -> Path:
    source_book = _book_from_extraction(source_extraction)
    target_book = _book_from_extraction(target_extraction)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if builder_mode == "simple":
        build_bilingual_epub(alignment, source_book, target_book, output_path)
        return output_path
    if builder_mode == "source_layout":
        build_bilingual_epub_on_source_layout(
            alignment,
            source_book,
            target_book,
            output_path,
            writeback_mode=writeback_mode,
            layout_direction=layout_direction,
            emit_translation_metadata=emit_translation_metadata,
            normalize_vertical_punctuation=normalize_vertical_punctuation,
            extract_mode=source_extraction.extract_mode,
            include_note_appendix=include_note_appendix,
            include_extra_target_appendix=include_extra_target_appendix,
        )
        return output_path
    raise ValueError(f"Unsupported builder_mode: {builder_mode}")


def build_bilingual_epub_from_alignment_json(
    *,
    alignment_json_path: str | Path,
    source_extraction: BookExtraction,
    target_extraction: BookExtraction,
    output_path: str | Path,
    builder_mode: str = "source_layout",
    writeback_mode: str = "paragraph",
    layout_direction: str = "horizontal",
    emit_translation_metadata: bool = False,
    normalize_vertical_punctuation: bool = True,
    include_note_appendix: bool = True,
    include_extra_target_appendix: bool = True,
) -> Path:
    alignment = load_alignment_result(alignment_json_path)
    return build_bilingual_epub_from_alignment(
        alignment=alignment,
        source_extraction=source_extraction,
        target_extraction=target_extraction,
        output_path=output_path,
        builder_mode=builder_mode,
        writeback_mode=writeback_mode,
        layout_direction=layout_direction,
        emit_translation_metadata=emit_translation_metadata,
        normalize_vertical_punctuation=normalize_vertical_punctuation,
        include_note_appendix=include_note_appendix,
        include_extra_target_appendix=include_extra_target_appendix,
    )


def run_bilingual_production(
    *,
    source_epub_path: str | Path,
    target_epub_path: str | Path,
    artifacts_dir: str | Path,
    source_lang: str,
    target_lang: str,
    aligner,
    allow_partial: bool = False,
    slice_plan: dict | None = None,
    slice_plan_path: str | Path | None = None,
    alignment_json_input_path: str | Path | None = None,
    builder_mode: str = "source_layout",
    writeback_mode: str = "paragraph",
    layout_direction: str = "horizontal",
    emit_translation_metadata: bool = False,
    normalize_vertical_punctuation: bool = True,
    include_note_appendix: bool = True,
    include_extra_target_appendix: bool = True,
) -> dict[str, object]:
    if (slice_plan is None) == (alignment_json_input_path is None):
        raise ValueError("Choose a slice plan or an existing alignment")
    artifacts_dir = Path(artifacts_dir)
    alignment_path = artifacts_dir / "alignment.json"
    reuse_alignment = (alignment_json_input_path is not None
                       and Path(alignment_json_input_path).resolve() == alignment_path.resolve())
    # Include the review files written by the standalone entry point as well.
    destinations = [artifacts_dir / name for name in (
        "source_extraction.json", "target_extraction.json", "slice_manifest.json",
        "preview.epub", "bilingual.epub", "review_queue.json", "review_queue.html",
        "epub_audit.json", "alignment_report.json", "review.html",
    )]
    if not reuse_alignment:
        destinations.append(alignment_path)
    check_outputs([source_epub_path, target_epub_path, slice_plan_path, alignment_json_input_path], destinations)
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    source_extraction = extract_book(source_epub_path, language=source_lang)
    target_extraction = extract_book(target_epub_path, language=target_lang)
    source_extraction_path = save_extraction_json(source_extraction, artifacts_dir / "source_extraction.json")
    target_extraction_path = save_extraction_json(target_extraction, artifacts_dir / "target_extraction.json")

    if alignment_json_input_path is not None:
        alignment = load_alignment_result(alignment_json_input_path)
        coverage = inspect_alignment(source_extraction, target_extraction, alignment)
        if not coverage["complete"] and not allow_partial:
            raise ValueError(f"Incomplete alignment JSON: {coverage}. Use --allow-partial for a preview.")
        slice_manifest = {"mode": "alignment_json_input", "path": str(Path(alignment_json_input_path)),
                          "coverage": coverage}
    else:
        alignment, slice_manifest = align_from_slice_plan(
            source_extraction=source_extraction,
            target_extraction=target_extraction,
            slice_plan=slice_plan,
            aligner=aligner,
            require_complete=not allow_partial,
        )

    if writeback_mode == "inline" and alignment.granularity != "sentence":
        raise ValueError("Inline writeback requires sentence granularity")
    if not reuse_alignment:
        save_alignment_result(alignment, alignment_path)
    (artifacts_dir / "slice_manifest.json").write_text(
        json.dumps(slice_manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    complete = slice_manifest.get("coverage", {}).get("complete")
    output_epub_path = artifacts_dir / ("preview.epub" if complete is False else "bilingual.epub")
    build_bilingual_epub_from_alignment(
        alignment=alignment,
        source_extraction=source_extraction,
        target_extraction=target_extraction,
        output_path=output_epub_path,
        builder_mode=builder_mode,
        writeback_mode=writeback_mode,
        layout_direction=layout_direction,
        emit_translation_metadata=emit_translation_metadata,
        normalize_vertical_punctuation=normalize_vertical_punctuation,
        include_note_appendix=include_note_appendix,
        include_extra_target_appendix=include_extra_target_appendix,
    )
    return {
        "artifacts_dir": str(artifacts_dir),
        "slice_coverage": slice_manifest.get("coverage"),
        "source_extraction_json": str(source_extraction_path),
        "target_extraction_json": str(target_extraction_path),
        "slice_manifest_json": str(artifacts_dir / "slice_manifest.json"),
        "alignment_json": str(alignment_path),
        "output_epub": str(output_epub_path),
    }


def write_json(path: str | Path, payload: dict | list) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _book_from_extraction(extraction: BookExtraction):
    if not extraction.source_path:
        raise ValueError("Extraction does not have source_path; builder APIs require source EPUB paths")
    return load_epub(extraction.source_path)
