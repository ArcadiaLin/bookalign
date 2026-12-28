"""Measure agreement with old bilingual layouts and controlled, synthetic disruptions.

Run from the repository root with python -m benchmarks.replay_examples.
Never save text, query a model, or treat old machine alignments as human labels.
"""

import argparse
from collections.abc import Iterator
from hashlib import sha256
import json
from pathlib import Path
from random import Random
import re
from zipfile import ZipFile

from lxml import etree

from bookalign.align.length import CPU_ALIGNERS
from bookalign.benchmark import Case, evaluate


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = {"en": "呼啸山庄.epub", "ja": "金阁寺-段落.epub"}
SCENARIOS = ("unchanged", "shift", "join", "mixed")
LETTERS = {"ja": re.compile("[ぁ-ヿ]"), "en": re.compile("[a-zA-Z]")}
HAN = re.compile("[一-鿿]")


def _text(p) -> str:
    # Exclude ruby readings, including the fallback parentheses.
    return "".join(p.xpath(".//text()[not(ancestor::*[local-name()='rt' or local-name()='rp'])]")).strip()


def old_rows(data: bytes, language: str) -> Iterator[tuple[str, str]]:
    """Accept only old sibling triples: original, Chinese translation, blank separator."""
    doc = etree.fromstring(data, parser=etree.XMLParser(resolve_entities=False, no_network=True, recover=True))
    if doc is None:
        return
    paragraphs = doc.xpath("//*[local-name()='p']")
    for left, right, space in zip(paragraphs, paragraphs[1:], paragraphs[2:]):
        if left.getnext() is not right or right.getnext() is not space:
            continue
        if not space.xpath("./*[local-name()='br']") or _text(space):
            continue
        s, t = _text(left), _text(right)
        if (len(LETTERS[language].findall(s)) >= 2 and HAN.search(t)
                and not LETTERS[language].search(t)):
            yield s, t


def _mixed(rows: list[tuple[str, str]], rng: Random):
    """Vary the gap and direction. Use a genuine counterpart as the one-sided unit."""
    source, target, gold = [], [], []
    i = 0
    while i < len(rows):
        s, t = rows[i]
        # Preserve the first and last row of each document. Inside it, draw
        # independent edits so paired insertions and deletions need not balance.
        draw = rng.randrange(100) if 0 < i < len(rows) - 2 else 100
        if draw < 2:
            source.append(s)
            gold.append((1, 0))
        elif draw < 4:
            target.append(t)
            gold.append((0, 1))
        elif draw < 10:
            s2, t2 = rows[i + 1]
            if draw < 7:
                source.extend([s, s2])
                target.append(t + t2)
                gold.append((2, 1))
            else:
                source.append(s + " " + s2)
                target.extend([t, t2])
                gold.append((1, 2))
            i += 1
        else:
            source.append(s)
            target.append(t)
            gold.append((1, 1))
        i += 1
    return source, target, tuple(gold)


def perturb(
    rows: list[tuple[str, str]], scenario: str, offset: int = 0, *, document: int = 0,
) -> tuple[list[str], list[str], tuple]:
    """Create reproducible changes to the two inventories."""
    if not 0 <= offset <= 16:
        raise ValueError("Use a perturbation offset between 0 and 16")
    if scenario not in SCENARIOS:
        raise ValueError("Unknown perturbation scenario")
    if scenario == "mixed":
        return _mixed(rows, Random(f"bookalign-v1:{document}:{offset}"))
    source, target, gold = [], [], []
    i = 0
    while i < len(rows):
        s, t = rows[i]
        slot = i % 48 - offset
        if scenario == "shift" and slot == 7 and i + 7 < len(rows):
            # Lose one translation. Reinsert an unrelated target six rows later.
            source.append(s)
            gold.append((1, 0))
        elif scenario == "join" and slot in (9, 30) and i + 1 < len(rows):
            s2, t2 = rows[i + 1]
            if slot == 9:
                source.extend([s, s2])
                target.append(t + t2)
                gold.append((2, 1))
            else:
                source.append(s + " " + s2)
                target.extend([t, t2])
                gold.append((1, 2))
            i += 1
        else:
            source.append(s)
            target.append(t)
            gold.append((1, 1))
            if scenario == "shift" and slot == 13 and i + 1 < len(rows):
                target.append("门边搁着一只没有署名的木匣，里面只有半张褪色的地图。")
                gold.append((0, 1))
        i += 1
    return source, target, tuple(gold)


def cases_from_book(path: Path, language: str, scenario: str, offset: int = 0) -> list[Case]:
    cases = []
    with ZipFile(path) as archive:
        for name in sorted(archive.namelist()):
            if not name.lower().endswith((".html", ".xhtml", ".htm")):
                continue
            rows = list(old_rows(archive.read(name), language))
            if len(rows) >= 16:
                source, target, steps = perturb(rows, scenario, offset, document=len(cases))
                cases.append(Case(f"{language}-{len(cases) + 1:03d}", language, "zh",
                                  scenario, source, target, (steps,)))
    if not cases:
        raise ValueError(f"No recognizable bilingual documents in {path}")
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--stride", type=int, default=32)
    parser.add_argument("--offset", type=int, default=0, help="Move synthetic edits by 0 to 16 paragraphs")
    args = parser.parse_args()
    reports = {}
    for language, name in EXAMPLES.items():
        path = ROOT / "examples" / name
        if args.output and args.output.resolve() == path.resolve():
            parser.error("Output must differ from the source book")
        reports[language] = {"sha256": sha256(path.read_bytes()).hexdigest()}
        for scenario in SCENARIOS:
            cases = cases_from_book(path, language, scenario, args.offset)
            results = {}
            for engine in ("index", *CPU_ALIGNERS):
                report = evaluate(cases, engine, stride=args.stride)
                summary = report["summary"]
                results[engine] = {**summary, "seconds": report["elapsed_seconds"]}
                print(language, scenario, engine, "mismatches/rows", summary["source_errors"],
                      "/", summary["source_count"], "longest", summary["longest_source_drift"],
                      "windows", summary.get("windows", 0), "reachable errors",
                      summary.get("source_errors_with_valid_links", 0))
            reports[language][scenario] = results
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps({"stride": args.stride, "offset": args.offset, "examples": reports}, indent=2),
                               encoding="utf-8")


if __name__ == "__main__":
    main()
