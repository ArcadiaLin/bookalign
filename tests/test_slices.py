"""Slice planning and coverage use both books, not just the returned pairs."""

from pathlib import Path
import subprocess
import sys

import pytest

from bookalign import BookExtraction, ChapterInfo, Segment, SegmentRecord
from bookalign.slices import align_from_slice_plan, inspect_alignment, inspect_slice_plan


def _extraction(name="body", spine=0):
    book = BookExtraction("zh", "filtered_preserve", "sentence")
    book.chapters.append(ChapterInfo(name, 0, spine, name, name))
    for i in range(3):
        record = SegmentRecord(Segment(str(i), "", spine, i, None), name, name, "paragraph")
        book.paragraph_segments.append(record)
        for j in range(2 if i == 1 else 1):
            sentence = Segment(f"{i}.{j}", "", spine, i, j)
            book.sentence_segments.append(SegmentRecord(sentence, name, name, "sentence"))
    return book


def _job(start=0, end=2, **kwargs):
    spec = {"chapter_id": "body", "start_para": start, "end_para": end}
    return {"source": spec.copy(), "target": spec.copy(), **kwargs}


class _Aligner:
    def __init__(self):
        self.calls = 0

    def align(self, source, target):
        self.calls += 1
        return [([i], [i], 1) for i in range(min(len(source), len(target)))]


def _run(jobs, engine, strict=False):
    return align_from_slice_plan(
        source_extraction=_extraction(), target_extraction=_extraction(spine=2),
        slice_plan={"jobs": jobs}, aligner=engine, require_complete=strict,
    )


def test_missing_body_is_reported_even_if_every_selected_sentence_is_paired():
    jobs = [_job(0, 0), _job(2, 2)]
    engine = _Aligner()
    with pytest.raises(ValueError, match="Unselected body"):
        _run(jobs, engine, strict=True)
    assert engine.calls == 0
    result, manifest = _run(jobs, engine)
    assert all(p.source and p.target for p in result.pairs)
    coverage = manifest["coverage"]
    assert not coverage["complete"]
    for side in ("source", "target"):
        assert coverage[side]["body_paragraphs"] == 3
        assert coverage[side]["unselected_body_count"] == 1
        assert coverage[side]["unselected_body"] == [{"chapter_id": "body", "start_para": 1, "end_para": 1}]


@pytest.mark.parametrize("side", ["source", "target"])
def test_overlap_between_sentence_and_paragraph_jobs_is_rejected_before_inference(side):
    jobs = [_job(0, 1), _job(2, 2, granularity="paragraph")]
    jobs[1][side]["start_para"] = 1
    engine = _Aligner()
    with pytest.raises(ValueError, match=f"Overlapping.*{side}"):
        _run(jobs, engine)
    assert engine.calls == 0


def test_sentence_and_paragraph_slices_can_cover_a_book():
    result, manifest = _run([_job(0, 1), _job(2, 2, granularity="paragraph")], _Aligner(), strict=True)
    assert manifest["coverage"]["complete"]
    assert len(result.pairs) == 4
    assert result.granularity == "mixed"


def test_legacy_pairs_format_and_paratext():
    source, target = _extraction(), _extraction()
    for record in source.paragraph_segments + source.sentence_segments:
        if record.segment.paragraph_idx == 0:
            record.segment.alignment_role = "retain"
    job = _job(0, 2)
    job["source"]["start_para"] = 1
    coverage = inspect_slice_plan(source, target, {"pairs": [job]})
    assert coverage["complete"]
    assert coverage["source"]["unselected_paratext_count"] == 1


@pytest.mark.parametrize("jobs, message", [
    ([], "non-empty"),
    ([_job(1, 0)], "bounds"),
    ([_job(3, 4)], "No paragraphs"),
    ([_job(granularity="word")], "granularity"),
    ([_job(2, 2), _job(0, 1)], "Out-of-order"),
    ([_job(0, 0, job_id="same"), _job(1, 2, job_id="same")], "duplicate"),
    ([_job(target={"chapter_id": "absent"})], "Unknown"),
])
def test_invalid_slice_plans(jobs, message):
    with pytest.raises(ValueError, match=message):
        _run(jobs, _Aligner())


def test_standalone_skill_copies_are_current():
    script = Path(__file__).resolve().parents[1] / "scripts" / "sync_skill_core.py"
    subprocess.run([sys.executable, str(script), "--check"], check=True)


def test_single_sided_job_records_reason_without_calling_an_aligner_for_it():
    engine = _Aligner()
    first, main = _job(0, 0), _job(1, 2)
    main["target"]["start_para"] = 0
    retain = {"source": first["source"], "retain_reason": "source preface"}
    result, manifest = _run([retain, main], engine, strict=True)
    assert engine.calls == 1
    assert manifest["coverage"]["source"]["retained_units"] == 1
    assert manifest["coverage"]["target"]["single_sided_units"] == 1
    assert result.retained_source_segments[0].filter_reason == "source preface"
    with pytest.raises(ValueError, match="retain_reason"):
        _run([{"source": first["source"]}, main], engine)


def test_alignment_inventory_detects_missing_sentence_in_imported_json():
    result, _ = _run([_job()], _Aligner())
    del result.pairs[2]
    actual = inspect_alignment(_extraction(), _extraction(spine=2), result)
    assert not actual["complete"]
    assert actual["target"]["partial_paragraphs"] == [
        {"chapter_id": "body", "paragraph": 1, "missing_sentences": [1]},
    ]


@pytest.mark.parametrize("corruption", ["duplicate", "order", "content", "mixed"])
def test_alignment_inventory_rejects_invalid_units(corruption):
    result, _ = _run([_job()], _Aligner())
    if corruption == "duplicate":
        result.retained_target_segments.append(result.pairs[0].target[0])
    elif corruption == "order":
        result.pairs.reverse()
    elif corruption == "content":
        result.pairs[1].source[0].text = "other edition"
    else:
        result.retained_source_segments.append(_extraction().paragraph_segments[1].segment)
    with pytest.raises(ValueError):
        inspect_alignment(_extraction(), _extraction(spine=2), result)


def test_engine_can_require_paragraph_jobs():
    engine = _Aligner()
    engine.granularity = "paragraph"
    result, _ = _run([_job()], engine, strict=True)
    assert result.granularity == "paragraph"
    with pytest.raises(ValueError, match="requires paragraph"):
        _run([_job(granularity="sentence")], engine)


def test_same_text_at_a_different_cfi_cannot_silently_redirect_writeback():
    source, target = _extraction(), _extraction(spine=2)
    result, _ = _run([_job()], _Aligner())
    source.sentence_segments[0].segment.cfi = "new"
    result.pairs[0].source[0].cfi = "old"
    with pytest.raises(ValueError, match="Changed source anchor"):
        inspect_alignment(source, target, result)
