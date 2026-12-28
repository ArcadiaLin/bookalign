import pytest

from bookalign.align.length import LengthAligner, LengthCosts
from bookalign.align.links import link_options, path_from_links
from bookalign.align.path import decode, encode
from bookalign.align.windows import review_windows
from bookalign.benchmark import evaluate, load_suite
from tests.test_benchmark import SUITE
from tests.test_length import _all_paths


def test_local_top_k_matches_exhaustive_sort():
    model = LengthCosts(["7", "hi", "?"], ["七", "7", "？"], rules=True)
    best = model.best_paths(8)
    expected = sorted(_all_paths(model))[:8]
    assert [v for v, _ in best] == pytest.approx([v for v, _ in expected])
    assert len({p for _, p in best}) == 8


def test_window_budget_and_shared_endpoints():
    source, target = ["a"] * 42, ["b"] * 42
    margins = [4.0] * 42
    for i in [0, 2, 8, 9, 38, 40]:
        margins[i] = 0.01
    steps = ((1, 1),) * 42
    windows = review_windows(source, target, steps, tuple(margins), rules=False, stride=12)
    assert windows[0].start == 0 and windows[-1].stop == 42
    assert all(x.stop <= y.start for x, y in zip(windows, windows[1:]))
    assert any(w.reasons == ("spot_check",) for w in windows)
    for w in windows:
        assert 1 <= w.stop - w.start <= (8 if "spot_check" in w.reasons else 12)
        assert w.candidates[0] == steps[w.start:w.stop]
        assert len(w.candidates) == len(set(w.candidates)) <= 5
        for path in w.candidates:
            assert decode(encode(path), w.source_stop-w.source_start, w.target_stop-w.target_start) == path


def test_adjacent_low_margin_regions_can_share_one_repair_boundary():
    n = 20
    scores = tuple(0.2 if i in {5, 10} else 4.0 for i in range(n))
    window, = review_windows(["a"] * n, ["b"] * n, ((1, 1),) * n, scores, rules=True, stride=0)
    assert (window.start, window.stop) == (2, 14)


def test_no_forced_questions_for_an_obvious_editorial_insertion():
    case = next(c for c in load_suite(SUITE) if c.name == "en-edge")
    analysis = LengthAligner(rules=True).analyze(case.source, case.target)
    windows = review_windows(case.source, case.target, analysis.steps, analysis.margins, rules=True)
    assert analysis.steps in case.gold
    assert not windows


def test_per_unit_candidates_allow_skips_merges_and_splits():
    steps = ((1, 1),) * 5
    selections = ["t1", "omitted", "t2_3", "t2_3", "t5"]
    links = [options[label] for options, label in zip(link_options(steps), selections, strict=True)]
    assert path_from_links(links, 5) == ((1, 1), (1, 0), (2, 2), (0, 1), (1, 1))


@pytest.mark.parametrize("links", [[(1, 2), (0, 1)], [(0, 2), (1, 3)], [(0, 1), None, (0, 1)], [(0, 4)]])
def test_incompatible_local_choices_must_be_rejected(links):
    with pytest.raises(ValueError):
        path_from_links(links, 3)


def test_spot_checks_and_link_choices_address_distinct_failure_modes():
    cases = load_suite(SUITE)
    full = evaluate(cases, "length-rules")["summary"]
    risk_only = evaluate(cases, "length-rules", stride=0)["summary"]
    assert full["source_errors_in_windows"] > risk_only["source_errors_in_windows"]
    assert full["source_errors_with_valid_links"] > full["source_errors_with_valid_option"]
    assert full["source_errors_with_valid_links"] <= full["source_errors"]
