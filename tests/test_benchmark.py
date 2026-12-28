import json
from pathlib import Path

import pytest

from bookalign import extract_book, save_extraction_json
from bookalign.align.path import decode, encode
from bookalign.benchmark import differences, evaluate, load_suite, measure
from tests.test_api import _book


SUITE = Path(__file__).resolve().parents[1] / "benchmarks" / "mini.json"


def test_public_suite_round_trips_and_saved_gold_scores_perfectly():
    cases = load_suite(SUITE)
    predictions = {c.name: encode(c.gold[-1]) for c in cases}
    report = evaluate(cases, "saved", predictions)
    assert report["summary"]["source_errors"] == report["summary"]["target_errors"] == 0
    assert report["summary"]["longest_source_drift"] == 0
    assert set(report["by_language"]) == {"en-zh", "ja-zh"}
    assert all(c.source[0] not in json.dumps(report, ensure_ascii=False) for c in cases)


def test_balanced_shift_cannot_hide_behind_total_coverage():
    case = next(c for c in load_suite(SUITE) if c.name == "ja-mailbox")
    row = measure(case, ((1, 1),) * 8)
    assert row["source_errors"] == row["target_errors"] == list(range(1, 7))
    assert row["longest_source_drift"] == 6


def test_whole_reference_required_and_opposite_single_sided_skips_are_equivalent():
    assert differences(((1, 0), (0, 1)), (((0, 1), (1, 0)),)) == ([], [])
    refs = (((2, 2), (1, 1), (1, 1)), ((1, 1), (1, 1), (2, 2)))
    assert len(differences(((1, 1),) * 4, refs)[0]) == 2


@pytest.mark.parametrize("value", ["1:1", "0:0 2:2", "3:1 -1:1", "1:1 1:1 1:1", "xy"])
def test_malformed_and_incomplete_paths_are_not_scored(value):
    with pytest.raises(ValueError):
        decode(value, 2, 2)


def test_frozen_extraction_slices_use_body_paragraphs_and_inclusive_bounds(tmp_path):
    b = _book("Sample", "zh", [("正文", "<p>第一章</p><p>甲。乙。</p><p>丙。</p>")])
    book = extract_book(b, language="zh")
    save_extraction_json(book, tmp_path / "book.json")
    sl = {"extraction": "book.json", "chapter_id": book.chapters[0].chapter_id, "end_para": 1}
    suite = tmp_path / "suite.json"
    suite.write_text(json.dumps({"version": 1, "cases": [{
        "id": "local", "language": "zh", "source": sl, "target": sl, "category": "local", "gold": ["1:1"],
    }]}), encoding="utf-8")
    assert load_suite(suite)[0].source == ["甲。乙。"]


def test_bertalign_benchmark_reuses_the_same_paragraphs_and_requires_local_weights(monkeypatch, tmp_path):
    case = load_suite(SUITE)[0]
    with pytest.raises(ValueError, match="model-path"):
        evaluate([case], "bertalign")

    def align(engine, source, target):
        assert engine.model_name == str(tmp_path.resolve())
        assert engine.device == "cpu"
        assert (source, target) == (case.source, case.target)
        return [([i], [i], 1.0) for i in range(len(source))]

    monkeypatch.setattr("bookalign.benchmark.BertalignAdapter.align", align)
    report = evaluate([case], "bertalign", model_path=tmp_path)
    assert report["summary"]["source_errors"] == 0


def test_replay_old_layout_only_uses_recognizable_sibling_triples():
    from benchmarks.replay_examples import old_rows

    data = """<body><p>Look up.</p><p>抬头。</p><p><br/></p><p>Skip me.</p>
    <p>Chapter title</p><p><br/></p><p>あ<ruby>雨<rt>あめ</rt></ruby>だ</p>
    <p>下雨了。</p><p><br/></p><p>Look out.</p><p>小心。</p></body>""".encode()
    assert list(old_rows(data, "en")) == [("Look up.", "抬头。")]
    assert list(old_rows(data, "ja")) == [("あ雨だ", "下雨了。")]


@pytest.mark.parametrize("scenario", ["unchanged", "shift", "join", "mixed"])
def test_known_disruptions_cover_both_sides(scenario):
    from benchmarks.replay_examples import perturb

    for n in range(16, 103):
        rows = [(f"Source {i}", f"译文{i}") for i in range(n)]
        source, target, gold = perturb(rows, scenario)
        assert decode(encode(gold), len(source), len(target)) == gold
        if scenario == "shift":
            assert gold.count((1, 0)) == gold.count((0, 1))


def test_mixed_edits_are_reproducible_and_leave_first_and_last_intact():
    from benchmarks.replay_examples import perturb

    rows = [(f"Source {i}", f"译文{i}") for i in range(512)]
    source, target, path = perturb(rows, "mixed")
    assert (source, target, path) == perturb(rows, "mixed")
    assert path != perturb(rows, "mixed", 2)[2] != perturb(rows, "mixed", document=1)[2]
    assert path[0] == path[-1] == (1, 1)
    assert set(path) == {(1, 0), (0, 1), (1, 1), (1, 2), (2, 1)}
