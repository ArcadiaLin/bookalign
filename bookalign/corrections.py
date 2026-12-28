"""Apply explicit human choices to a new alignment while preserving both books' units."""

from __future__ import annotations

import argparse
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

from bookalign.align.path import decode, encode, spans
from bookalign.alignment_json import load_alignment_snapshot, save_alignment_result
from bookalign.models.types import AlignedPair, AlignmentResult
from bookalign.review import plan_reviews


def _rebuild(pairs: list[AlignedPair], path: str) -> list[AlignedPair]:
    left = [s for p in pairs for s in p.source]
    right = [s for p in pairs for s in p.target]
    steps = decode(path, len(left), len(right))
    current = tuple((len(p.source), len(p.target)) for p in pairs)
    if steps == current:
        return [replace(p, locked=True) for p in pairs]
    # Human choices have no model score. Locked pairs are skipped on the next review.
    return [
        AlignedPair(left[i:k], right[j:l], 0.0, job_id=pairs[0].job_id, locked=True)
        for i, k, j, l in spans(steps)
    ]


def apply_corrections(alignment: AlignmentResult, edits: dict, *, alignment_sha256: str) -> AlignmentResult:
    """Recompute eligible boundaries. Only a validated path may move existing units."""
    if (not isinstance(edits, dict) or type(edits.get("version")) is not int
            or edits["version"] != 1 or not isinstance(edits.get("edits"), list)):
        raise ValueError("Expected a version 1 human correction file")
    if not alignment_sha256 or edits.get("alignment_sha256") != alignment_sha256:
        raise ValueError("Corrections belong to a different alignment. Reopen the original JSON.")
    if not edits["edits"]:
        raise ValueError("No confirmed windows to apply")
    stride, candidates = edits.get("stride"), edits.get("candidates")
    if type(stride) is not int or type(candidates) is not int:
        raise ValueError("Invalid review settings")
    tasks = plan_reviews(alignment, stride=stride, candidates=candidates, pair_range=edits.get("pair_range"))
    windows = {f"window-{t.start:06d}": t for t in tasks}
    changes = []
    for edit in edits["edits"]:
        if not isinstance(edit, dict) or not isinstance(edit.get("id"), str):
            raise ValueError("Invalid correction entry")
        task = windows.pop(edit["id"], None)
        if task is None:
            raise ValueError("Unknown, locked or repeated review window")
        start, stop = task.start, task.stop
        if (edit.get("pairs") != [start, stop] or any(type(n) is not int for n in edit["pairs"])
                or edit.get("original") != encode(task.window.candidates[0])):
            raise ValueError("Window boundaries or original path changed")
        group = alignment.pairs[start:stop]
        if any(p.locked or p.job_id != group[0].job_id for p in group):
            raise ValueError("Cannot replace a locked pair or cross a slice boundary")
        changes.append((start, stop, _rebuild(group, edit.get("path"))))

    result = []
    cursor = 0
    for start, stop, pairs in sorted(changes):
        if start < cursor:
            raise ValueError("Overlapping review windows")
        result.extend(alignment.pairs[cursor:start])
        result.extend(pairs)
        cursor = stop
    result.extend(alignment.pairs[cursor:])
    return replace(alignment, pairs=result)


def apply_file(source: Path, corrections: Path, output: Path) -> AlignmentResult:
    if output.exists() or output.resolve() in {source.resolve(), corrections.resolve()}:
        raise ValueError("Choose a new output file. Existing files are never replaced.")
    alignment, identity = load_alignment_snapshot(source)
    edits = json.loads(corrections.read_text(encoding="utf-8"))
    result = apply_corrections(alignment, edits, alignment_sha256=identity)
    if sha256(source.read_bytes()).hexdigest() != identity:
        raise ValueError("Alignment changed while reading")
    save_alignment_result(result, output, overwrite=False)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("alignment", type=Path)
    parser.add_argument("corrections", type=Path, help="Human choices exported by the local review page")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = apply_file(args.alignment, args.corrections, args.output)
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.error(str(error))
    print(json.dumps({"pairs": len(result.pairs), "locked_pairs": sum(p.locked for p in result.pairs)}))


if __name__ == "__main__":
    main()
