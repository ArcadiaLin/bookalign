"""End-to-end sequential proofreading with synthetic, non-linguistic correspondences."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess
import sys

from lxml import html
import pytest

from bookalign.align.path import encode
from bookalign.align.queues import Match, build_queues, expand_path, reciprocal_prefix
from bookalign.alignment_json import load_alignment_result, save_alignment_result
from bookalign.corrections import apply_corrections, apply_file
from bookalign.decision_session import DecisionSession
from bookalign.models.types import AlignedPair, AlignmentResult, Segment
from bookalign.proofread import proofread
from bookalign.review import write_review_artifacts


def draft(left, right, *, chapter=0, name="other"):
    assert len(left) == len(right)

    def unit(t, i):
        return [Segment(t, f"loc-{chapter}-{i}", chapter, i, None)] if t else []

    return AlignmentResult(
        [AlignedPair(unit(s, i), unit(t, i), 1.0) for i, (s, t) in enumerate(zip(left, right))],
        "ja", "zh", "paragraph", score_kind="placeholder", aligner_name=name,
    )


def shifted(n=10):
    left = [f"unit-{i}" for i in range(n)]
    return draft(left, left[:1] + left[2:-1] + ["extra", left[-1]], name="Bertalign-LaBSE")


def choice(question, key, probability=0.97):
    options = question["criteria"]
    assert key in options
    distribution = {o: probability if o == key else (1-probability)/(len(options)-1) for o in options}
    return {"type": "choice", "choice": key, "probabilities": distribution}


class Oracle:
    """A bilingual dictionary where translations share atom labels across languages."""
    provider = "offline"
    model = "fixture"
    usd_per_million = "0.10"
    max_tokens_per_request = 100

    def __init__(self):
        self.asked = []

    def answer(self, query, key, question):
        if query.mode == "proof_chapters":
            return {"type": "noul", "noul": 0.98}
        if query.mode == "proof_rows":
            current = query.state[key]
            match = " ".join(current["original"]) == " ".join(current["translation"])
            return {"type": "noul", "noul": 0.99 if match else 0.01}
        assert query.mode == "proof_links"
        prefix = "t" if key[0] == "s" else "s"
        words = set(query.state[key].split())
        hits = [n[1:] for n, t in query.state.items() if n.startswith(prefix) and words.intersection(t.split())]
        return choice(question, prefix + "_".join(hits) if hits else "gap")

    def decide(self, query):
        self.asked.append(query)
        return {"model": self.model, "answers": {
            key: self.answer(query, key, q) for key, q in query.questions.items()
        }, "usage": {"input_tokens": 50}}


def session(tmp_path, backend=None, **limits):
    return DecisionSession(backend or Oracle(), tmp_path / "cache", live=True, **limits)


def patch(report, window):
    return {"version": 1, "kind": "proofread", "selection": report["selection"],
            "alignment_sha256": report.get("alignment_sha256", "x"), "edits": [{
                "id": window["id"], "pairs": window["pairs"], "original": window["candidates"][0],
                "path": window["suggested_path"],
            }]}


@pytest.mark.parametrize("n,batch,lookahead", [(7, 1, 2), (22, 4, 4), (68, 8, 5)])
def test_double_queue_recovers_a_shift_across_request_boundaries(tmp_path, n, batch, lookahead):
    original = shifted(n)
    before = deepcopy(original)
    dm = session(tmp_path)
    report = proofread(original, session=dm, batch_size=batch, lookahead=lookahead)
    assert original == before
    assert report["coverage"]["screened_pairs"] == n and report["coverage"]["unchecked_pairs"] == 0
    assert report["chapter_counts"] == {"agree": 1}
    window, = report["windows"]
    assert window["pairs"] == [1, n - 1]
    assert window["status"] == "suggest" and len(window["trace"]) > 1
    assert window["suggested_path"] == "1:0 " + "1:1 "*(n - 3) + "0:1"
    moving = [turn for turn in window["trace"] if turn["advance"]]
    assert moving[1]["source"][0] == moving[1]["target"][0] + 1
    if lookahead == 2:
        assert window["trace"][0]["stop"] == "lookahead"
        assert moving[0]["source"] == [1, 5]
    assert window["trace"][-1]["stop"] == "closed"
    result = apply_corrections(original, patch(report, window), alignment_sha256="x")
    assert len(result.pairs) == n + 1 and len(original.pairs) == n
    assert all(p.locked for p in result.pairs[1:-1])
    for side in ("source", "target"):
        assert [s for p in result.pairs for s in getattr(p, side)] == [s for p in original.pairs for s in getattr(p, side)]
    again = proofread(original, session=DecisionSession(Oracle(), tmp_path / "cache"), batch_size=batch, lookahead=lookahead)
    assert again["windows"] == report["windows"]
    assert again["usage"]["requests"] == 0 and again["usage"]["cache_hits"] == report["planned_requests"]
    assert "unit-" not in json.dumps(report)
    assert all("unit-" not in f.read_text() for f in (tmp_path / "cache").glob("*.json"))


@pytest.mark.parametrize("left,right,expected", [
    (["a", "b c", "d"], ["a b", "c", "d"], None),
    (["a", "b", "c d"], ["a b", "c", "d"], "2:1 1:2"),
    (["a b", "c", "d"], ["a", "b", "c d"], "1:2 2:1"),
    (["extra", "a", "b"], ["a", "b", "bonus"], "1:0 1:1 1:1 0:1"),
    (["a", "b", "extra"], ["bonus", "a", "b"], "0:1 1:1 1:1 1:0"),
])
def test_bidirectional_split_merge_and_one_sided_tails(tmp_path, left, right, expected):
    report = proofread(draft(left, right), session=session(tmp_path), scope="rows")
    w, = report["windows"]
    if expected is None:
        assert w["reason"] == "nonreciprocal" and "suggested_path" not in w
    else:
        assert w["suggested_path"] == expected


def test_confirmation_depends_on_symmetric_choices_with_visible_endpoints():
    gap = Match(None, None, 0.95, gap=True)
    unknown = Match(None, None, 0.96)
    yes = Match(0, 1, 0.96)
    for a, b, reason in (
        ([gap], [gap], "both_unmatched"), ([gap], [yes], "no_anchor"),
        ([yes], [unknown], "uncertain_link"), ([yes], [replace(yes, probability=0.5)], "uncertain_link"),
        ([yes], [replace(yes, stop=2)], "nonreciprocal"),
    ):
        prefix = reciprocal_prefix(a, b, more_left=False, more_right=False)
        assert prefix.steps == () and prefix.reason == reason
    assert not reciprocal_prefix([yes], [yes, gap], more_left=False, more_right=True).steps
    assert reciprocal_prefix([yes], [yes, gap], more_left=False, more_right=False).steps == ((1, 1), (0, 1))


def test_budget_and_replay_never_mark_unasked_pairs_or_unfinished_repairs_complete(tmp_path):
    book = shifted(8)
    off = proofread(book, batch_size=4)
    assert off["usage"]["requests"] == 0 and off["planned_requests"] == 3
    assert off["coverage"]["screened_pairs"] == 0
    assert off["coverage"]["first_unchecked_pair"] == 0 and not off["windows"]
    replay = proofread(book, session=DecisionSession(Oracle(), tmp_path/"cache"))
    assert replay["chapter_counts"] == {"pending": 1}
    assert replay["coverage"]["unanswered_by_reason"] == {"cache_miss": 1}
    partial = proofread(book, session=session(tmp_path, max_requests=2), batch_size=4)
    assert partial["coverage"]["screened_pairs"] == partial["coverage"]["first_unchecked_pair"] == 4
    assert partial["coverage"]["unanswered_by_reason"]["budget"]
    assert partial["windows"][0]["reason"] == "incomplete_context"
    assert not any("suggested_path" in w for w in partial["windows"])
    blocked = proofread(book, session=session(tmp_path, max_requests=1), batch_size=4)
    assert blocked["usage"]["cache_hits"] == 2
    assert blocked["coverage"]["screened_pairs"] == 8 and blocked["coverage"]["unanswered_followups"] == 1
    assert blocked["windows"][0]["reason"] == "budget"
    complete = proofread(book, session=session(tmp_path), batch_size=4)
    assert complete["coverage"]["unanswered_followups"] == 0
    assert complete["usage"]["cache_hits"] == 3 and complete["counts"] == {"suggest": 1}


def test_slice_lock_crossing_and_retained_content_are_not_sent(tmp_path):
    book = shifted(12)
    book.pairs[2].locked = True
    book.pairs[4].source.append(Segment("crossing", "", 91, 0, None))
    book.retained_target_segments = [Segment("private", "", 90, 0, None)]
    for pair in book.pairs[7:]:
        pair.job_id = "second"
    dm = session(tmp_path)
    report = proofread(book, session=dm, pair_range=[1, 10])
    assert [c["pairs"] for c in report["chapters"]] == [[1, 2], [3, 4], [5, 7], [7, 10]]
    assert [c["reason"] for c in report["skipped"]] == ["locked", "cross_chapter"]
    assert report["coverage"]["retained_target"] == report["coverage"]["locked_pairs"] == 1
    assert report["coverage"]["unchecked_pairs"] == 1 and report["coverage"]["first_unchecked_pair"] == 4
    for q in dm.backend.asked:
        assert all(x not in str(q) for x in ("unit-0", "private", "crossing", "unit-11"))
    for start, stop in [(1, 3), (4, 5), (6, 8), (9, 11), (0, 2)]:
        path = encode((len(p.source), len(p.target)) for p in book.pairs[start:stop])
        edit = patch(report, {"id": f"window-{start:06d}", "pairs": [start, stop],
                             "candidates": [path], "suggested_path": path})
        with pytest.raises(ValueError, match="crossing"):
            apply_corrections(book, edit, alignment_sha256="x")


def test_controls_chapter_gate_comparison_and_manual_bypass(tmp_path):
    class Swapped(Oracle):
        def answer(self, query, key, question):
            if query.mode == "proof_chapters":
                return {"type": "noul", "noul": 0.23 if key == "c1" else 0.80}
            if query.mode == "proof_neighbors":
                if query.state["original"] == ["a b"]:
                    return choice(question, "c2", 0.63)
                return choice(question, "c1", 0.92)
            return super().answer(query, key, question)

    book = draft(["a", "b"], ["c", "d"])
    book.pairs.extend(draft(["c", "d"], ["a", "b"], chapter=1).pairs)
    dm = session(tmp_path, Swapped())
    report = proofread(book, session=dm)
    assert report["chapter_counts"] == {"hold": 2}
    assert [c["comparison"]["preferred_block"] for c in report["chapters"]] == [1, 0]
    assert [q.mode for q in dm.backend.asked] == ["proof_chapters", "proof_neighbors", "proof_neighbors"]
    assert not report["windows"] and report["coverage"]["unchecked_pairs"] == 4
    part = proofread(book, session=dm, scope="chapters", pair_range=(0, 2))
    assert len(part["chapters"]) == 1 and "comparison" not in part["chapters"][0]
    assert part["coverage"]["unchecked_pairs"] == 2
    bypass = proofread(book, session=dm, scope="rows", pair_range=[0, 2])
    assert bypass["chapter_counts"] == {"bypassed": 1} and bypass["coverage"]["screened_pairs"] == 2
    assert bypass["windows"][0]["reason"] == "both_unmatched"


def test_sentence_grain_projection_preserves_original_paths_on_unchanged_paragraphs(tmp_path):
    book = draft(["a", "b", "c", "d", "e"], ["a", "b", "d", "extra", "e"])
    book.granularity = "sentence"
    for p in book.pairs[:2]:
        p.source[0].paragraph_idx = p.target[0].paragraph_idx = 0
    queues = build_queues(book, 0, 5, "paragraph")
    assert [u.text for u in queues.left] == ["a b", "c", "d", "e"]
    assert [(r.start, r.stop) for r in queues.rows] == [(0, 2), (2, 3), (3, 4), (4, 5)]
    assert encode(expand_path(book, queues, queues.rows, ((1, 1), (1, 0), (1, 1), (0, 1), (1, 1)))) == (
        "1:1 1:1 1:0 1:1 0:1 1:1")
    assert encode(expand_path(book, queues, queues.rows, ((2, 1), (1, 2), (1, 1)))) == "3:2 1:2 1:1"
    for level, count in [("paragraph", 4), ("unit", 5)]:
        report = proofread(book, session=session(tmp_path), level=level)
        assert report["chapters"][0]["rows"] == count
        assert report["windows"][0]["pairs"] == [2, 4]
        assert report["windows"][0]["suggested_path"] == "1:0 1:1 0:1"
    # One side of the existing path can reach its paragraph boundary before the other.
    book.pairs[2].target[0].paragraph_idx = 0
    assert build_queues(book, 0, 5, "paragraph").rows[0].stop == 3


def test_all_one_sided_and_locked_sections_need_no_provider(tmp_path):
    book = draft(["a", "b", "c"], ["", "", ""])
    book.pairs[0].locked = True
    report = proofread(book, session=session(tmp_path))
    assert report["planned_requests"] == 0 and report["windows"] == []
    assert report["coverage"]["unchecked_pairs"] == 2
    assert report["chapter_counts"] == {"one_sided": 1}


@pytest.mark.parametrize("options", [
    {"threshold": 0.5}, {"level": "auto"}, {"scope": "chapter"}, {"batch_size": 0},
    {"lookahead": 9}, {"pair_range": (4, 2)}, {"pair_range": (True, 2)},
])
def test_invalid_options_cannot_spend(tmp_path, options):
    dm = session(tmp_path)
    with pytest.raises(ValueError):
        proofread(shifted(), session=dm, **options)
    assert not dm.backend.asked


def test_shortlists_fit_and_oversized_text_is_not_truncated_into_a_vote(tmp_path):
    class Small(Oracle):
        def accepts(self, query):
            if query.mode == "proof_rows":
                return len(query.state) <= 2 and "too-long" not in str(query.state)
            if query.mode == "proof_links":
                return query.questions["s1"]["criteria"]["t1"] == "t1"
            return True

    book = shifted(9)
    book.pairs.insert(0, deepcopy(book.pairs[0]))
    book.pairs[0].source[0].text = "too-long"
    dm = session(tmp_path, Small())
    report = proofread(book, session=dm, scope="rows")
    assert report["coverage"]["unanswered_by_reason"] == {"oversized_window": 1}
    assert report["coverage"]["first_unchecked_pair"] == 0 and report["coverage"]["screened_pairs"] == 9
    assert report["windows"][0]["status"] == "suggest"
    assert all(t["options"] == "labels" for t in report["windows"][0]["trace"])
    assert all("too-long" not in str(q) for q in dm.backend.asked)


def test_abstention_terminates_and_keeps_manual_edit_available(tmp_path):
    class Unsure(Oracle):
        def answer(self, query, key, question):
            if query.mode == "proof_links":
                return choice(question, "unsure", 0.99)
            return super().answer(query, key, question)

    report = proofread(shifted(19), session=session(tmp_path, Unsure()))
    window, = report["windows"]
    assert "suggested_path" not in window and "alternative_path" not in window
    assert window["reason"] == "uncertain_link"
    assert [t["source"] for t in window["trace"]] == [[1, 5], [1, 9]]
    assert all(t["advance"] == "" for t in window["trace"])


@pytest.mark.skipif(not shutil.which("node"), reason="Optional JS round trip")
def test_proofread_page_and_skill_export_only_human_confirmations(tmp_path):
    root = Path(__file__).resolve().parents[1]
    source, report_path, page = (tmp_path / name for name in ("book.json", "check.json", "check.html"))
    book = shifted(14)
    book.pairs[2].source[0].text += " </script><script>alert(1)</script>"
    save_alignment_result(book, source)
    _, report = write_review_artifacts(source, report_path, page, evaluator=proofread, session=session(tmp_path))
    assert "alert(1)" not in report_path.read_text()
    doc = html.fromstring(page.read_text(encoding="utf-8"))
    data = json.loads(doc.get_element_by_id("data").text)
    assert len(doc.xpath("//script")) == 2 and "alert(1)" in data["windows"][0]["source"][1]
    subprocess.run(["node", "--check", "-"], input=doc.xpath("//script[not(@type)]")[0].text,
                   encoding="utf-8", check=True)
    logic = root / "bookalign" / "review_patch.js"
    js = """
const {makePatch,readPatch} = require(process.argv[1]);
const assert = require("node:assert/strict");
const data = JSON.parse(require("node:fs").readFileSync(0,"utf-8"));
const w=data.windows[0];
assert.equal(makePatch(data,new Map()).edits.length,0);
const patch=makePatch(data,new Map([[w.id,w.suggested_path]]));
assert.deepEqual(makePatch(data,readPatch(data,patch)),patch);
assert.throws(()=>readPatch(data,{...patch,selection:[1,2]}));
assert.throws(()=>readPatch(data,{...patch,kind:undefined}));
console.log(JSON.stringify(patch));
"""
    output = subprocess.run(["node", "-e", js, str(logic)], input=json.dumps(data), encoding="utf-8",
                            capture_output=True, check=True)
    edits = tmp_path / "edits.json"
    edits.write_text(output.stdout)
    result = apply_file(source, edits, tmp_path / "fixed.json")
    assert result == apply_corrections(book, patch(report, report["windows"][0]),
                                       alignment_sha256=report["alignment_sha256"])
    assert load_alignment_result(source) == book
    with pytest.raises(ValueError, match="new output"):
        apply_file(source, edits, tmp_path / "fixed.json")
    inspector = root / "skills/bookalign-labse/scripts/inspect_review.py"

    def inspect(*args):
        output = subprocess.run([sys.executable, str(inspector), str(source), str(report_path), *args],
                                encoding="utf-8", capture_output=True, check=True)
        return json.loads(output.stdout)

    summary = inspect("--chapters-only")
    assert "checks" not in summary["chapters"][0] and summary["coverage"]["screened_pairs"] == 14
    summary = inspect("--below-agreement", "0.5", "--max-chars", "0")
    assert "alert(1)" not in str(summary) and summary["windows"][0]["stop"] == "closed"


def test_ambiguous_compact_options_get_one_text_comparison_within_budget(tmp_path):
    class LabelsUnsure(Oracle):
        def answer(self, query, key, question):
            if query.mode == "proof_links" and query.questions["s1"]["criteria"]["t1"] == "t1":
                return choice(question, "unsure")
            return super().answer(query, key, question)

    book = shifted(6)
    report = proofread(book, session=session(tmp_path, LabelsUnsure(), max_requests=3))
    window, = report["windows"]
    assert window["reason"] == "budget" and report["coverage"]["unanswered_followups"] == 1
    complete = proofread(book, session=session(tmp_path, LabelsUnsure(), max_requests=1))
    window, = complete["windows"]
    assert [t["options"] for t in window["trace"]] == ["labels", "text"]
    assert window["status"] == "suggest"
    assert complete["usage"]["cache_hits"] == 3 and complete["usage"]["requests"] == 1


def test_focus_samples_quiet_spans_and_reports_chapter_imbalance_before_spending(tmp_path):
    texts = [f"clean-{n}" for n in range(100)]
    book = draft(texts, texts)
    book.pairs += draft(["extra", "gap", "same"], ["", "", "same"], chapter=1).pairs
    plan = proofread(book, focus=True)
    assert plan["coverage"]["check_first"] == [{"block": 1, "pairs": [100, 103], "reason": "mostly_gaps"}]
    assert plan["coverage"]["mostly_gap_blocks"] == 1
    assert plan["planned_requests"] < proofread(book)["planned_requests"]
    dm = session(tmp_path)
    checked = proofread(book, session=dm, focus=True)
    coverage = checked["coverage"]
    assert 0 < coverage["not_selected_pairs"] == coverage["unchecked_pairs"] < len(book.pairs)
    assert sum(b - a for a, b in checked["chapters"][0]["unselected"]) == coverage["not_selected_pairs"]
    assert checked["chapters"][0]["focus"][0]["reasons"] == ["spot_check"]
    assert checked["chapters"][1]["source_only_pairs"] == 2
    assert coverage["unchecked_pairs"] + coverage["screened_pairs"] == len(book.pairs)
    assert "clean-0'" not in str([q.state for q in dm.backend.asked if q.mode == "proof_rows"])
    # A sampled middle of a longer drift cannot pose as a self-contained repair.
    part = proofread(shifted(70), scope="rows", focus=True, session=session(tmp_path))
    assert part["windows"] and all(w["reason"] == "incomplete_context" for w in part["windows"])
    assert all(r["stage"] == "rows" for r in part["requests"])


def test_optional_inventory_catches_legacy_gaps_and_rejects_wrong_editions_before_spending(tmp_path):
    from benchmarks.demo import demo
    from bookalign.slices import inspect_saved_books

    demo(tmp_path)
    book = load_alignment_result(tmp_path / "alignment.json")
    books = (tmp_path / "source.epub", tmp_path / "target.epub")
    good = proofread(book, books=books, scope="chapters")
    assert good["inventory"]["complete"] and good["coverage"]["missing_body_paragraphs"] == {"source": 0, "target": 0}
    assert "chapter_id" not in json.dumps(good)
    dm = session(tmp_path)
    with pytest.raises(ValueError, match="native draft"):
        proofread(replace(book, aligner_name="external"), session=dm, books=books)
    with pytest.raises(ValueError, match="native draft"):
        inspect_saved_books(replace(book, pairs=[]), books, retain_unmatched=True)
    with pytest.raises(ValueError):
        proofread(book, session=dm, books=books[::-1])
    with pytest.raises(ValueError, match="read the source EPUB"):
        proofread(book, session=dm, books=(tmp_path/"alignment.json", books[1]))
    with pytest.raises(ValueError, match="overwrite inputs"):
        write_review_artifacts(tmp_path / "alignment.json", books[0], evaluator=proofread, books=books, session=dm)
    assert not dm.backend.asked
    partial = replace(book, pairs=book.pairs[1:])
    report = proofread(partial, books=books, pair_range=(2, 5), scope="rows", session=dm)
    assert report["coverage"]["selected_pairs"] == 3  # Checking the books still covers the whole draft.
    assert report["coverage"]["missing_body_paragraphs"] == {"source": 1, "target": 1}
    missing = report["inventory"]["source"]
    assert missing["inside_aligned_spines"] == 1
    assert missing["incomplete_body"] == [{"spine": 0, "start_para": 0, "end_para": 0}]
    with pytest.raises(ValueError, match="inside an aligned"):
        inspect_saved_books(partial, books, retain_unmatched=True)


def test_wholly_unmatched_documents_can_be_retained_explicitly_without_touching_pairs(tmp_path):
    from benchmarks.demo import demo
    from bookalign.slices import inspect_saved_books

    demo(tmp_path)
    book = load_alignment_result(tmp_path / "alignment.json")
    legacy = replace(book, pairs=book.pairs[8:])
    before = deepcopy(legacy)
    books = (tmp_path / "source.epub", tmp_path / "target.epub")
    recovered, check = inspect_saved_books(legacy, books, retain_unmatched=True)
    assert check["complete"] and check["source"]["added_paragraphs"] == 8
    assert check["target"]["added_paragraphs"] == 8
    assert legacy == before and recovered.pairs == legacy.pairs
    assert all(s.filter_reason == "unmatched_source_chapter" for s in recovered.retained_source_segments[-8:])
    assert inspect_saved_books(recovered, books, retain_unmatched=True)[0] == recovered


def test_mixed_input_coalesces_sentences_and_respects_job_breaks():
    book = draft(["a", "b", "c"], ["x", "y", "z"])
    book.granularity = "mixed"
    for i, p in enumerate(book.pairs[:2]):
        for u in p.source + p.target:
            u.sentence_idx = i
            u.paragraph_idx = 0
    book.pairs[2].job_id = "paragraph"
    assert [c["rows"] for c in proofread(book)["chapters"]] == [1, 1]
    assert [c["rows"] for c in proofread(book, level="unit")["chapters"]] == [2, 1]


def test_follow_drift_shares_batches_with_full_pass_and_stops_at_an_unanswered_edge(tmp_path):
    book = shifted(16)
    initial = proofread(book, scope="rows", follow_drift=True)
    assert initial["focus"] and initial["coverage"]["not_selected_pairs"] == 8
    assert initial["planned_requests"] == 1 and initial["coverage"]["expanded_batches"] == 0
    limited = proofread(book, scope="rows", follow_drift=True, session=session(tmp_path, max_requests=1))
    assert limited["coverage"]["screened_pairs"] == limited["coverage"]["unchecked_pairs"] == 8
    assert limited["coverage"]["unanswered_followups"] == 1
    assert limited["requests"][1]["expanded"] and limited["requests"][1]["reason"] == "budget"
    assert limited["windows"][0]["reason"] == "incomplete_context"
    restored = proofread(book, scope="rows", follow_drift=True, session=session(tmp_path))
    assert restored["usage"]["cache_hits"] == 1 and restored["coverage"]["expanded_pairs"] == 8
    assert restored["chapters"][0]["expanded"] == [[8, 16]] and not restored["chapters"][0]["unselected"]
    assert restored["windows"][0]["status"] == "suggest"
    full = proofread(book, scope="rows", session=session(tmp_path, max_requests=0))
    assert not full["usage"]["requests"] and full["windows"] == restored["windows"]
    assert full["usage"]["cache_hits"] == restored["planned_requests"]


def test_follow_drift_never_recurses_or_crosses_a_lock(tmp_path):
    book = shifted(33)
    book.pairs[-1].locked = True
    report = proofread(book, scope="rows", follow_drift=True, session=session(tmp_path))
    assert report["chapters"][0]["expanded"] == [[0, 8], [16, 24]]
    assert report["coverage"]["locked_pairs"] == 1 and report["coverage"]["expanded_batches"] == 2
    assert report["coverage"]["screened_pairs"] == 24
    assert report["chapters"][0]["unselected"] == [[24, 32]]
    assert report["windows"][0]["reason"] == "incomplete_context" and not report["windows"][0]["trace"]
    assert not any(r["stage"] == "links" for r in report["requests"])
