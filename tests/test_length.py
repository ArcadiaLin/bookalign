import json
import random
import subprocess
import sys
from pathlib import Path

from ebooklib import epub
import pytest

from bookalign import extract_book
from bookalign.align.length import LengthAligner, LengthCosts, _MOVES
from bookalign.align.path import spans
from bookalign.alignment_json import load_alignment_result
from bookalign.epub.audit import audit_epub
from bookalign.epub.reader import get_spine_documents, read_epub
from tests.test_api import _book


def _all_paths(model, i=0, j=0):
    if i == model.n and j == model.m:
        yield 0.0, ()
    for op, (a, b, _) in enumerate(_MOVES):
        if i + a <= model.n and j + b <= model.m:
            for cost, suffix in _all_paths(model, i + a, j + b):
                yield cost + model.cost(i, j, op), ((a, b), *suffix)


@pytest.mark.parametrize("rules", [False, True])
def test_optimal_path_and_every_step_margin_against_exhaustive_search(rules):
    rng = random.Random(7091)
    for n in range(1, 5):
        for m in range(1, 5):
            src = [rng.choice(["Room 5", "Yes?", "Yellow", "Small" * 10]) for _ in range(n)]
            tgt = [rng.choice(["5号", "真的吗？", "好", "译注：附文"]) for _ in range(m)]
            result = LengthAligner(rules=rules).analyze(src, tgt)
            paths = [(cost, set(spans(p))) for cost, p in _all_paths(LengthCosts(src, tgt, rules=rules))]
            optimum = min(cost for cost, _ in paths)
            assert result.cost == pytest.approx(optimum)
            for edge, gap in zip(spans(result.steps), result.margins, strict=True):
                alternative = min(cost for cost, edges in paths if edge not in edges)
                assert gap == pytest.approx(alternative - optimum)


@pytest.mark.parametrize("n,m", [(0, 0), (1, 0), (0, 3), (2, 119), (151, 2), (12, 12), (120, 93)])
def test_banded_path_partitions_both_sides(n, m):
    beads = LengthAligner(band=1).align(["a"] * n, ["b"] * m)
    assert [i for a, _, _ in beads for i in a] == list(range(n))
    assert [j for _, b, _ in beads for j in b] == list(range(m))
    assert all(score >= 0 for _, _, score in beads)


def test_cell_budget_rejects_before_allocating_large_matrix():
    with pytest.raises(ValueError, match="cell budget"):
        LengthAligner(max_cells=50).analyze(["a"] * 50, ["b"] * 60)


def test_equal_lengths_can_be_wrong_with_large_margins():
    result = LengthAligner(rules=True).analyze(["cat", "dog", "owl"], ["猫咪猫", "猫头鹰", "小白兔"])
    assert result.steps == ((1, 1),) * 3
    assert min(result.margins) > 1


def test_questions_only_count_when_both_editions_use_similar_punctuation():
    source = ["帰ったか。", "家にいたか。", "ああ。"]
    target = ["回去了吗？", "在家吗？", "嗯。"]
    plain = LengthCosts(source, target, rules=False)
    gated = LengthCosts(source, target, rules=True)
    assert not gated.use_questions
    assert plain.cost(0, 0, 0) == gated.cost(0, 0, 0)
    assert LengthCosts(["何？", "いつ？"], target, rules=True).use_questions


def _write_books(tmp_path):
    left, right = tmp_path / "source.epub", tmp_path / "target.epub"
    src = _book("S", "ja", [("第一章", "<p>夏です。暑い。</p><p>晴れた。</p>")])
    tgt = _book("T", "zh", [("第一章", "<p>夏天了。很热。</p><p>放晴了。</p>")])
    epub.write_epub(str(left), src)
    epub.write_epub(str(right), tgt)
    return left, right


def test_cli_cpu_epub_and_json_rebuild_do_not_import_model_frameworks(tmp_path):
    left, right = _write_books(tmp_path)
    artifact = tmp_path / "alignment.json"
    driver = (
        "import sys; from bookalign.cli import main; main(); "
        "assert not set(sys.modules) & {'torch','faiss','numpy','sentence_transformers','googletrans'}"
    )
    for flag, filename in [("--alignment-json-output", "cpu.epub"), ("--alignment-json-input", "again.epub")]:
        output = tmp_path / filename
        subprocess.run([
            sys.executable, "-c", driver, str(left), str(right), str(output),
            "--aligner", "length-rules", flag, str(artifact),
        ], check=True)
        assert not audit_epub(output)["issues"]
        markup = get_spine_documents(read_epub(output))[0][1].get_content().decode()
        assert markup.index("夏です。暑い。") < markup.index("夏天了。很热。") < markup.index("晴れた。")
    result = load_alignment_result(artifact)
    assert result.granularity == "paragraph"
    assert result.score_kind == "path_margin"
    assert len(result.pairs) == 2
    assert all(s.sentence_idx is None for pair in result.pairs for s in pair.source + pair.target)
    payload = json.loads(artifact.read_text(encoding="utf-8"))
    del payload["score_kind"]
    artifact.write_text(json.dumps(payload), encoding="utf-8")
    assert load_alignment_result(artifact).score_kind == "unknown"


def test_standalone_skill_cpu_build_and_audit(tmp_path):
    left, right = _write_books(tmp_path)
    plan = tmp_path / "plan.json"
    job = {"granularity": "paragraph"}
    for side, path, lang in [("source", left, "ja"), ("target", right, "zh")]:
        job[side] = {"chapter_id": extract_book(path, language=lang).chapters[0].chapter_id}
    plan.write_text(json.dumps({"jobs": [job]}), encoding="utf-8")
    script = Path(__file__).resolve().parents[1] / "skills/bookalign-labse/scripts/build_bilingual_epub.py"
    output = tmp_path / "output"
    subprocess.run([
        sys.executable, str(script), "--source-epub", str(left), "--target-epub", str(right),
        "--artifacts-dir", str(output), "--aligner", "length", "--slice-plan-json", str(plan),
    ], cwd=tmp_path, check=True)
    assert json.loads((output / "epub_audit.json").read_text(encoding="utf-8"))["issues"] == []
    report = json.loads((output / "alignment_report.json").read_text(encoding="utf-8"))
    assert report["score_kind"] == "path_margin"
    assert report["slice_coverage"]["complete"]
    assert (output / "bilingual.epub").is_file()
