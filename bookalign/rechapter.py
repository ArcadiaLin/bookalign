"""Rebuild a pair of working EPUBs from matching numbered chapter runs, entirely offline."""

from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from ebooklib.epub import EpubException
from lxml import etree

from bookalign.api import extract_book
from bookalign.epub.audit import audit_epub
from bookalign.epub.reader import read_epub
from bookalign.epub.reflow import reflow
from bookalign.logical import corresponding_sections
from bookalign.slices import inspect_slice_plan, inventory_id

SIDES = ("source", "target")


def _extract(book, language):
    return extract_book(book, language=language, granularity="paragraph", include_sentences=False)


def _write_side(path, original, view, parts, output):
    digest = sha256(path.read_bytes()).hexdigest()
    new_boundaries = len(parts) != len(view.chapters) or any(
        p.stop - p.start != ch.paragraph_count for p, ch in zip(parts, view.chapters)
    )
    if new_boundaries:
        reflow(original, view, parts, output, digest)
        if audit_epub(output)["issues"]:
            raise ValueError("Internal link check failed in the reflowed copy")
        result = _extract(output, view.language)
    else:
        output.write_bytes(path.read_bytes())
        result = view
    if len(parts) != len(result.chapters):
        raise ValueError("Unexpected working document count")
    # Prove that the entire extracted text is present, in order, in the promised files.
    if (len(view.paragraph_segments) != len(result.paragraph_segments) or
            any(a.segment.text != b.segment.text
                for a, b in zip(view.paragraph_segments, result.paragraph_segments))):
        raise ValueError("Reflow changed the ordered paragraph text")
    for p, ch in zip(parts, result.chapters):
        if (ch.paragraph_count != p.stop - p.start or
                any(row.segment.chapter_idx != ch.spine_idx
                    for row in result.paragraph_segments[p.start:p.stop])):
            raise ValueError("Working chapter boundaries differ from the source ranges")
    return result, {
        "original_sha256": digest, "working_sha256": sha256(output.read_bytes()).hexdigest(),
        "reflowed": new_boundaries, "paragraphs": len(view.paragraph_segments),
        "original_documents": len(view.chapters), "working_documents": len(result.chapters),
        "cross_file_chapters": sum(bool(p.number) and len(p.ranges(view)) > 1 for p in parts),
        "note_blocks": sum(r.segment.paratext_kind == "note_body" for r in view.paragraph_segments),
    }


def _plan(originals, views, parts):
    jobs, mapping = [], []
    offsets = [0, 0]

    def emit(specs, volume=0, number=0):
        position = len(jobs) + 1
        job = {"job_id": f"volume-{volume:02d}-chapter-{number:03d}" if volume else f"extra-{position:04d}",
               "granularity": "paragraph"}
        row = {"job": position, "volume": volume, "number": number}
        for side, i in specs:
            p = parts[side][i]
            ch = views[side].chapters[i]
            key = SIDES[side]
            job[key] = {"chapter_id": ch.chapter_id}
            if volume:
                job[key]["include_headings"] = True
            else:
                job["retain_reason"] = "outside_numbered_chapters"
            row[key] = {"working_spine": ch.spine_idx, "original_ranges": p.ranges(originals[side])}
            offsets[side] += 1
        jobs.append(job)
        mapping.append(row)

    while True:
        for side in (0, 1):
            while offsets[side] < len(parts[side]) and not parts[side][offsets[side]].number:
                emit([(side, offsets[side])])
        if offsets[0] == len(parts[0]):
            break
        chapter = parts[0][offsets[0]]
        emit(list(enumerate(offsets)), chapter.volume, chapter.number)
    plan = {"version": 1, "source_inventory_id": inventory_id(views[0]),
            "target_inventory_id": inventory_id(views[1]), "jobs": jobs, "unmatched": []}
    if not inspect_slice_plan(*views, plan)["complete"]:
        raise ValueError("The working plan does not cover both books")
    return plan, mapping


def prepare_books(source: Path, target: Path, directory: Path, *, source_lang: str, target_lang: str):
    """Build traceable copies. Do not replace the two originals or existing user work."""
    if directory.exists():
        raise ValueError("Choose a new output directory for the two working books and their plan")
    paths = (source, target)
    books = [read_epub(p) for p in paths]
    originals = [_extract(book, lang) for book, lang in zip(books, (source_lang, target_lang))]
    parts = corresponding_sections(*originals)
    volumes = Counter(p.volume for p in parts[0] if p.number)
    summary = {"volumes": list(volumes.values()), "chapters": sum(volumes.values())}
    directory.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory.parent) as tmp:
        staging = Path(tmp)
        views = []
        for key, path, book, original, sections in zip(SIDES, paths, books, originals, parts):
            view, summary[key] = _write_side(path, book, original, sections, staging / f"{key}.epub")
            views.append(view)
        plan, mapping = _plan(originals, views, parts)
        summary.update(retained_jobs=len(mapping) - summary["chapters"], complete=True)
        manifest = {"format": "bookalign.chapters.v1", **summary, "sections": mapping}
        directory.mkdir()
        for path in staging.iterdir():
            with path.open("rb") as src, (directory / path.name).open("xb") as dst:
                copyfileobj(src, dst)
        for name, obj in (("chapters.json", manifest), ("slices.json", plan)):
            with (directory / name).open("x", encoding="utf-8") as file:
                json.dump(obj, file, ensure_ascii=False, indent=2)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--source-lang", required=True)
    parser.add_argument("--target-lang", required=True)
    parser.add_argument("--output-dir", type=Path, required=True, help="New local directory for private working copies")
    args = parser.parse_args()
    try:
        summary = prepare_books(args.source, args.target, args.output_dir,
                                source_lang=args.source_lang, target_lang=args.target_lang)
    except (OSError, ValueError, BadZipFile, EpubException, etree.LxmlError) as error:
        parser.error(str(error))
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
