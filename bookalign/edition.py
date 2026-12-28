"""Plan and typeset a private reading edition from an alignment and its two originals."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from zipfile import BadZipFile

from bookalign.edition_review import review_structure
from bookalign.editorial import draft_plan, load_edition, reading_chapters, validate_plan
from bookalign.output_paths import check_outputs
from bookalign.review import add_decision_options, decision_session


def _save(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    plan = commands.add_parser("plan", help="Project paragraphs, resolve notes and flag uncertain placement")
    build = commands.add_parser("build", help="Validate an edited plan and typeset offline")
    for command in (plan, build):
        command.add_argument("source", type=Path)
        command.add_argument("target", type=Path)
        command.add_argument("alignment", type=Path)
        command.add_argument("--output", "-o", type=Path, required=True)
    plan.add_argument("--restore-printed-notes", action="store_true",
                      help="Restore an isolated printed note only from a unique matching word and ruby reading")
    add_decision_options(plan, payload="anonymous structural features")
    plan.set_defaults(html=None, max_requests=2)
    build.add_argument("--plan", type=Path, required=True)
    build.add_argument("--report", type=Path, required=True)
    build.add_argument("--cover", type=Path, help="Optional JPEG or PNG jacket")
    build.add_argument("--html", type=Path, help="Also write a single-file offline reader")
    args = parser.parse_args()
    inputs = [args.source, args.target, args.alignment]
    try:
        if args.action == "plan":
            check_outputs([*inputs, args.env_file], [args.output],
                          directories=[args.cache_dir or args.output.parent / "decision-cache"])
            session = decision_session(parser, args)
            edition = load_edition(*inputs, restore_printed_notes=args.restore_printed_notes)
            draft = draft_plan(edition)
            validate_plan(edition, draft)
            review = review_structure(edition, draft, session)
            _save(args.output, {**draft, "review": review})
            summary = {"chapters": len(reading_chapters(draft)), "notes": [len(v.notes) for v in edition.books],
                       "restored_references": len(draft["restored_references"]),
                       "review": review["counts"], "usage": review["usage"]}
        else:
            from bookalign.epub.publication import publish

            check_outputs([*inputs, args.plan, args.cover], [args.output, args.report, args.html])
            selected = json.loads(args.plan.read_text(encoding="utf-8-sig"))
            if not isinstance(selected, dict):
                raise ValueError("Expected a reading plan object")
            edition = load_edition(*inputs, restore_printed_notes=bool(selected.get("restored_references")))
            report = publish(edition, selected, args.output, cover=args.cover, html=args.html)
            _save(args.report, report)
            summary = report["counts"]
        print(json.dumps(summary, ensure_ascii=False))
    except (KeyError, ValueError, OSError, TypeError, BadZipFile) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
