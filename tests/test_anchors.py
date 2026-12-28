import pytest

from benchmarks.textberg import evaluate as textberg, relations
from bookalign.align.anchors import lexical_anchors
from bookalign.align.length import LengthAligner, LengthCosts
from bookalign.align.path import spans
from bookalign.benchmark import evaluate, load_suite
from tests.test_benchmark import SUITE
from tests.test_length import _all_paths


def test_only_mutual_nearby_matches_with_distinct_support():
    assert lexical_anchors(["PORT", "小港"], ["Port", "港口"]) == {0: (0, 1), 1: (1, 1)}
    assert lexical_anchors(["星"], ["星", "星"]) == {}
    assert lexical_anchors(["星星星", "星"], ["星"]) == {}
    assert lexical_anchors(["星月"], ["星", "月"]) == {}
    assert lexical_anchors(["星"] + [""]*9, [""]*9 + ["星"]) == {}
    assert lexical_anchors(["人"]*30, ["人"]*30) == {}
    assert lexical_anchors([], ["星"]) == {}
    assert lexical_anchors(["星"], []) == {}


def test_shared_words_are_soft_bounded_evidence_with_valid_path_margins():
    left = ["PORT", "春風", "Encore"]
    right = ["Port", "春风", "encore"]
    engine = LengthAligner.from_name("length-anchors")
    result = engine.analyze(left, right)
    model = LengthCosts(left, right, rules=True, anchors=lexical_anchors(left, right))
    all_paths = [(cost, set(spans(path))) for cost, path in _all_paths(model)]
    assert result.cost == pytest.approx(min(cost for cost, _ in all_paths))
    for edge, gap in zip(spans(result.steps), result.margins, strict=True):
        alternate = min(cost for cost, path in all_paths if edge not in path)
        assert gap == pytest.approx(alternate - result.cost)
    with pytest.raises(ValueError, match="Unknown"):
        LengthAligner.from_name("other")


def test_no_shared_script_leaves_length_rules_unchanged():
    a, b = ["No.", "Yes.", "Sun."], ["不。", "对。", "阳光。"]
    assert LengthAligner.from_name("length-anchors").analyze(a,b) == LengthAligner(rules=True).analyze(a,b)


def test_mini_anchor_variant_shortens_the_known_balanced_drift():
    suite = load_suite(SUITE)
    baseline = evaluate(suite, "length-rules")
    anchors = evaluate(suite, "length-anchors")
    for field in ("source_errors", "longest_source_drift"):
        assert anchors["summary"][field] < baseline["summary"][field]


def test_textberg_scoring_respects_noncontiguous_and_unlabelled_indices():
    src, tgt = relations([([0, 2], [1]), ([2], [2]), ([3], []), ([], [0])], 4, 3)
    assert src[2] == {1, 2} and src[3] == set() and 1 not in src
    assert tgt[0] == set() and tgt[1] == {0, 2}
    with pytest.raises(ValueError, match="out of bounds"):
        relations([([4], [2])], 4, 3)
    stats = textberg("length-anchors")["summary"]
    assert stats["documents"] == 7 and stats["source_labelled"] == 987
    assert stats["source_unlabelled"] == 4 and stats["target_unlabelled"] == 5
