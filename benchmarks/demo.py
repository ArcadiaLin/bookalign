"""Build an original, offline Japanese–Chinese example from the public test cases."""

from hashlib import sha256
from html import escape
import argparse
import json
from pathlib import Path

from ebooklib import epub

from bookalign.align.length import LengthAligner
from bookalign.align.path import encode
from bookalign.api import extract_book
from bookalign.benchmark import load_suite
from bookalign.corrections import apply_file
from bookalign.epub.audit import audit_epub
from bookalign.pipeline import run_bilingual_epub_pipeline
from bookalign.review import review
from bookalign.review_html import write_review_html
from bookalign.slices import inspect_alignment


def write_book(path: Path, language: str, chapters) -> None:
    book = epub.EpubBook()
    book.set_identifier(f"bookalign-demo-{language}")
    book.set_title("港の小景" if language == "ja" else "港口小景")
    book.set_language(language)
    docs = []
    for number, rows in enumerate(chapters, 1):
        doc = epub.EpubHtml(title=f"第{number}章", file_name=f"chapter{number}.xhtml", lang=language)
        doc.set_content("".join(f'<p id="p{i}">{escape(t)}</p>' for i, t in enumerate(rows)))
        book.add_item(doc)
        docs.append(doc)
    book.spine = docs
    book.toc = tuple(docs)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    epub.write_epub(str(path), book)


def harbor_cases():
    cases = {c.name: c for c in load_suite(Path(__file__).with_name("mini.json"))}
    return [cases[k] for k in ("ja-mailbox", "ja-rain", "ja-dialogue", "ja-lighthouse")]


def demo(directory: Path):
    if directory.exists() and any(directory.iterdir()):
        raise ValueError("Choose a new or empty demo directory")
    directory.mkdir(parents=True, exist_ok=True)
    chapters = harbor_cases()
    source, target = directory / "source.epub", directory / "target.epub"
    write_book(source, "ja", [c.source for c in chapters])
    write_book(target, "zh", [c.target for c in chapters])
    books = dict(source_epub_path=source, target_epub_path=target, builder_mode="source_layout",
                 source_lang="ja", target_lang="zh")
    artifact = directory / "alignment.json"
    draft = directory / "draft.epub"
    result = run_bilingual_epub_pipeline(**books, output_path=draft, aligner=LengthAligner(rules=True),
                                         alignment_json_output_path=artifact)
    left, right = extract_book(source, language="ja"), extract_book(target, language="zh")
    report = review(result)
    report["alignment_sha256"] = sha256(artifact.read_bytes()).hexdigest()
    write_review_html(result, report, directory / "review.html")

    # Only this synthetic demo uses labels to simulate previously exported human choices.
    sample = {key: report[key] for key in ("version", "alignment_sha256", "stride", "candidates")}
    sample["edits"] = []
    for item in report["windows"]:
        start, stop = item["pairs"]
        original = result.pairs[start:stop]
        l = [s.text for p in original for s in p.source]
        r = [s.text for p in original for s in p.target]
        case = next((c for c in chapters if c.source == l and c.target == r), None)
        if case:
            sample["edits"].append({"id": item["id"], "pairs": [start, stop],
                                    "original": item["candidates"][0], "path": encode(case.gold[0])})
    sample_path = directory / "example-edits.json"
    reviewed = directory / "reviewed.json"
    sample_path.write_text(json.dumps(sample, indent=2), encoding="utf-8")
    corrected = apply_file(artifact, sample_path, reviewed)
    final = directory / "reviewed.epub"
    run_bilingual_epub_pipeline(**books, output_path=final, alignment_json_input_path=reviewed)
    checks = {
        "draft": inspect_alignment(left, right, result),
        "reviewed": inspect_alignment(left, right, corrected),
        "epub": {p.name: audit_epub(p) for p in (draft, final)},
    }
    for file, content in (("review.json", report), ("checks.json", checks)):
        (directory / file).write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
    if (not all(checks[stage]["complete"] for stage in ("draft", "reviewed"))
            or any(audit["issues"] for audit in checks["epub"].values())):
        raise ValueError("Demo verification failed. See checks.json")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("out/bookalign-demo"))
    args = parser.parse_args()
    try:
        result = demo(args.output)
    except ValueError as exc:
        parser.error(str(exc))
    print(f"Open {args.output / 'review.html'} ({len(result['windows'])} windows, 0 model requests).")
