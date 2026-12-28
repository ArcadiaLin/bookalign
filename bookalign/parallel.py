"""Import existing bilingual pairs, or export a text-only copy after proofreading."""

from __future__ import annotations

import argparse
import csv
from dataclasses import replace
import json
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from ebooklib import epub
from lxml import etree

from bookalign.alignment_json import load_alignment_result, save_alignment_result
from bookalign.epub.reader import get_spine_documents, read_epub
from bookalign.models.types import AlignedPair, AlignmentResult, Segment
from bookalign.output_paths import check_outputs


def _jsonl(path):
    with path.open(encoding="utf-8-sig") as stream:
        for line, text in enumerate(stream, 1):
            if not text.strip():
                continue
            try:
                row = json.loads(text)
            except ValueError:
                raise ValueError(f"Invalid JSON on line {line}") from None
            if not isinstance(row, dict) or "source" not in row or "target" not in row:
                raise ValueError(f"Expected source and target on line {line}")
            yield row


def _tsv(path):
    chapter = 0
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, delimiter="\t", strict=True)
        for cells in reader:
            if not cells:
                chapter += 1
                continue
            if len(cells) != 2:
                raise ValueError(f"Expected two TSV columns at line {reader.line_num}")
            yield {"chapter": chapter, "source": cells[0], "target": cells[1]}


def _texts(value, number):
    if value is None or value == "":
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or any(not isinstance(v, str) or not v.strip() for v in value):
        raise ValueError(f"Expected nonempty text units or an empty side at row {number}")
    return value


def import_pairs(path: Path, *, source_lang="und", target_lang="und", epub_layout="simple") -> AlignmentResult:
    """Rows stay in reading order. A change of chapter label starts a new section."""
    suffix = path.suffix.lower()
    if epub_layout not in ("simple", "alternating") or (suffix != ".epub" and epub_layout != "simple"):
        raise ValueError("Select a valid EPUB layout for an EPUB file")
    if suffix == ".epub":
        rows = _epub_rows(path, epub_layout)
    elif suffix in (".tsv", ".jsonl"):
        rows = _tsv(path) if suffix == ".tsv" else _jsonl(path)
    else:
        raise ValueError("Import a .jsonl, .tsv or paired .epub file. Use native alignment JSON directly.")

    pairs = []
    previous, chapter = None, -1
    for number, row in enumerate(rows, 1):
        label = row.get("chapter", 0)
        if type(label) not in (str, int):
            raise ValueError(f"Expected a chapter name or number at row {number}")
        if label != previous:
            chapter += 1
            previous = label
            offsets = {"source": 0, "target": 0}
        job, locked = row.get("job_id", f"section-{chapter}"), row.get("locked", False)
        if not isinstance(job, str) or type(locked) is not bool:
            raise ValueError(f"Expected a string job_id and boolean locked at row {number}")
        sides = {}
        for side in ("source", "target"):
            texts = _texts(row[side], number)
            sides[side] = [Segment(text, "", chapter, offsets[side] + i, None) for i, text in enumerate(texts)]
            offsets[side] += len(texts)
        if not sides["source"] and not sides["target"]:
            raise ValueError(f"Both sides are empty at row {number}")
        pairs.append(AlignedPair(**sides, score=0.0, job_id=job, locked=locked))
    if not pairs:
        raise ValueError("No aligned pairs found")
    return AlignmentResult(pairs, source_lang, target_lang, "paragraph", score_kind="unknown", aligner_name="external")


def _name(element):
    return etree.QName(element).localname


def _children(element):
    if (element.text or "").strip() or any((child.tail or "").strip() for child in element):
        raise ValueError("Text outside a paired block")
    return list(element)


def _paragraph(element):
    if _name(element) != "p" or any(_name(child) not in ("span", "em", "i", "b", "strong", "br")
                                    for child in element.iterdescendants()):
        raise ValueError("Unexpected markup in a text-only paired paragraph")
    for br in element.xpath(".//*[local-name()='br']"):
        br.tail = "\n" + (br.tail or "")
    return "".join(element.itertext()).strip()


def _simple(elements):
    for group in elements:
        if _name(group) != "section" or "paragraph-block" not in group.get("class", "").split():
            raise ValueError("Expected BookAlign simple layout")
        for pair in _children(group):
            if _name(pair) != "div" or "sentence-pair" not in pair.get("class", "").split():
                raise ValueError("Expected a sentence pair")
            sides = []
            for side, p, marker in zip(("source", "target"), _children(pair), ("[原文缺失]", "[未对齐]"), strict=True):
                classes = p.get("class", "").split()
                text = _paragraph(p)
                if f"{side}-sentence" not in classes or not text:
                    raise ValueError("Missing one side of a pair")
                if f"empty-{side}" in classes:
                    if text != marker:
                        raise ValueError("Invalid empty-side marker")
                    text = ""
                marked = [node for node in p if "bookalign-unit" in node.get("class", "").split()]
                if marked:
                    if not text or _children(p) != marked or any(_name(node) != "span" for node in marked):
                        raise ValueError("Missing a text unit in a marked pair")
                    text = ["".join(node.itertext()).strip() for node in marked]
                sides.append(text)
            flags = [pair.get(k, "0") for k in ("data-bookalign-locked", "data-bookalign-job-start")]
            if any(flag not in ("0", "1") for flag in flags):
                raise ValueError("Invalid pair metadata")
            yield sides[0], sides[1], flags[0] == "1", flags[1] == "1"


def _alternating(elements):
    # Only at the user's explicit request. Blank separators may follow a pair.
    left = None
    for p in elements:
        text = _paragraph(p)
        if left is not None:
            if not text:
                raise ValueError("Missing second paragraph")
            yield left, text, False, False
            left = None
        elif text:
            left = text
    if left is not None:
        raise ValueError("Odd number of paragraphs")


def _epub_rows(path, layout):
    """Read recognized text-only pairs. Never guess which side arbitrary markup belongs to."""
    parse = _simple if layout == "simple" else _alternating
    parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True, remove_comments=True)
    for chapter, doc in get_spine_documents(read_epub(path)):
        try:
            root = etree.fromstring(doc.content, parser)
            body, = root.xpath("./*[local-name()='body']")
            elements = _children(body)
            if elements and _name(elements[0]) == "h1":
                elements = elements[1:]
            count = job = 0
            for left, right, locked, new_job in parse(elements):
                job += new_job
                yield {"chapter": chapter, "source": left, "target": right,
                       "job_id": f"section-{chapter}-{job}", "locked": locked}
                count += 1
            if not count:
                raise ValueError("No pairs in this document")
        except (ValueError, etree.XMLSyntaxError) as error:
            raise ValueError(f"Cannot read spine {chapter} as {layout} pairs. "
                             "Use the original alignment JSON or an explicit JSONL/TSV export.") from error


def _sections(alignment):
    from bookalign.review import _chapter_ranges

    # An edit lock is part of a row, not a new chapter in an exported book.
    view = replace(alignment, pairs=[replace(p, locked=False) if p.locked else p for p in alignment.pairs])
    for start, stop in _chapter_ranges(view):
        yield alignment.pairs[start:stop]


def _write_epub(alignment, sections, output):
    from bookalign.epub.builder import build_bilingual_epub

    # Give the plain-text edition its own continuous spine. In the simple
    # builder an unassigned target-only section uses the target chapter index.
    pairs = []
    for chapter, section in enumerate(sections):
        job = f"section-{chapter}" if any(p.source for p in section) else ""
        for pair in section:
            pairs.append(replace(pair, job_id=job,
                                 source=[replace(s, chapter_idx=chapter) for s in pair.source],
                                 target=[replace(s, chapter_idx=chapter) for s in pair.target]))
    originals = []
    for language in (alignment.source_lang, alignment.target_lang):
        book = epub.EpubBook()
        book.set_title(language or "und")
        book.set_language(language or "und")
        originals.append(book)
    with TemporaryDirectory(dir=output.parent) as folder:
        built = Path(folder) / "parallel.epub"
        build_bilingual_epub(replace(alignment, pairs=pairs), *originals, built)
        with built.open("rb") as src, output.open("xb") as dest:
            copyfileobj(src, dest)


def export_pairs(alignment: AlignmentResult, output: Path) -> None:
    """Export readable pairs. Native JSON remains the authoritative editable document."""
    if not alignment.pairs:
        raise ValueError("No aligned pairs to export")
    suffix = output.suffix.lower()
    if suffix not in (".jsonl", ".tsv", ".epub"):
        raise ValueError("Export to a new .jsonl, .tsv or .epub file")
    if suffix != ".epub" and (alignment.retained_source_segments or alignment.retained_target_segments):
        raise ValueError("Unpaired retained material requires EPUB appendices. Keep the native JSON or export .epub.")
    sections = list(_sections(alignment))
    output.parent.mkdir(parents=True, exist_ok=True)
    if suffix == ".epub":
        return _write_epub(alignment, sections, output)
    with output.open("x", encoding="utf-8", newline="") as stream:
        tsv = csv.writer(stream, delimiter="\t")
        for chapter, section in enumerate(sections):
            if chapter and suffix == ".tsv":
                tsv.writerow([])
            for pair in section:
                left, right = ([s.text for s in side] for side in (pair.source, pair.target))
                if suffix == ".tsv":
                    tsv.writerow(["\n".join(left), "\n".join(right)])
                else:
                    row = {"chapter": chapter, "source": left, "target": right,
                           "job_id": pair.job_id, "locked": pair.locked}
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    ingest = modes.add_parser("import", help="Convert an existing parallel text to native alignment JSON")
    ingest.add_argument("input", type=Path, help="JSONL, headerless two-column TSV or a simple paired EPUB")
    ingest.add_argument("--output", type=Path, required=True)
    ingest.add_argument("--source-lang", default="und")
    ingest.add_argument("--target-lang", default="und")
    ingest.add_argument("--epub-layout", choices=("simple", "alternating"), default="simple",
                        help="Only use alternating if all body paragraphs alternate original and translation")
    export = modes.add_parser("export", help="Write a plain-text edition of a native alignment")
    export.add_argument("input", type=Path)
    export.add_argument("--output", type=Path, required=True, help="New .tsv, .jsonl or .epub file")
    retain = modes.add_parser("retain-unmatched", help="Keep missing body text from wholly unpaired EPUB documents")
    retain.add_argument("input", type=Path, help="Native alignment JSON with original locations")
    retain.add_argument("--books", nargs=2, type=Path, required=True, metavar=("ORIGINAL", "TRANSLATION"))
    retain.add_argument("--output", type=Path, required=True, help="New alignment JSON")
    args = parser.parse_args()
    additions = {}
    try:
        check_outputs([args.input, *getattr(args, "books", [])], [args.output])
        if args.output.exists():
            raise ValueError("Choose a new output file")
        if args.action == "import":
            alignment = import_pairs(args.input, source_lang=args.source_lang, target_lang=args.target_lang,
                                     epub_layout=args.epub_layout)
            save_alignment_result(alignment, args.output, overwrite=False)
        elif args.action == "retain-unmatched":
            from bookalign.slices import inspect_saved_books

            alignment, check = inspect_saved_books(load_alignment_result(args.input), args.books, retain_unmatched=True)
            additions = {f"retained_new_{side}_paragraphs": check[side].get("added_paragraphs", 0)
                         for side in ("source", "target")}
            save_alignment_result(alignment, args.output, overwrite=False)
        else:
            alignment = load_alignment_result(args.input)
            export_pairs(alignment, args.output)
    except (OSError, ValueError, TypeError, KeyError, csv.Error, epub.EpubException, BadZipFile, etree.Error) as error:
        parser.error(str(error))
    print(json.dumps({**additions, "pairs": len(alignment.pairs), "locked_pairs": sum(p.locked for p in alignment.pairs),
                      "source_units": sum(len(p.source) for p in alignment.pairs),
                      "target_units": sum(len(p.target) for p in alignment.pairs)}))


if __name__ == "__main__":
    main()
