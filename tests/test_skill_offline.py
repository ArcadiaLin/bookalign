"""The standalone Skill should expose bounded evidence without default remote use."""

import json
import os
from pathlib import Path
import subprocess
import sys

from benchmarks.demo import demo


SKILL = Path(__file__).resolve().parents[1] / "skills/bookalign-labse"


def _run(cwd, script, *args, ok=True):
    complete = subprocess.run(
        [sys.executable, str(SKILL / script), *map(str, args)], cwd=cwd,
        env={**os.environ, "HF_TOKEN": "secret-fixture", "HTTPS_PROXY": "https://secret-fixture@localhost",
             "PYTHONIOENCODING": "utf-8"},
        text=True, capture_output=True, encoding="utf-8",
    )
    assert "secret-fixture" not in complete.stdout + complete.stderr
    assert (complete.returncode == 0) == ok, complete.stderr
    return json.loads(complete.stdout) if ok else complete.stderr


def test_real_offline_smoke_and_redacted_setup_check(tmp_path):
    report = _run(tmp_path, "scripts/check_environment.py", "--core-only", "--json")
    assert report["recommended_backend"] == "length-rules"
    assert report["hf_token_present"] and report["offline_ready"]
    assert report["torch"] == {"checked": False}
    assert report["proxy_env"]["HTTPS_PROXY"] is True
    assert len({k.casefold() for k in report["proxy_env"]}) == len(report["proxy_env"])
    smoke = _run(tmp_path, "scripts/smoke_test.py", "--json")
    assert smoke["ok"] and smoke["alignment_pair_count"] == 2
    assert smoke["aligner"] == "length-rules"


def test_skill_only_shows_requested_windows_and_respects_locks(tmp_path):
    directory = tmp_path / "demo"
    demo(directory)
    source, target = directory / "source.epub", directory / "target.epub"
    alignment = directory / "alignment.json"
    edits, corrected = directory / "example-edits.json", tmp_path / "locked.json"
    build = ("scripts/build_bilingual_epub.py", "--source-epub", source, "--target-epub", target, "--compact")
    start = _run(tmp_path, *build, "--artifacts-dir", "start", "--alignment-json-input", alignment)
    assert start["complete"] and start["review"]["windows"] == 3
    assert not start["review"]["requests"] and "slice_coverage" not in start
    report = tmp_path / start["review_queue_json"]
    assert (tmp_path / start["review_queue_html"]).is_file()
    assert "鍵" not in report.read_text(encoding="utf-8")
    query = ("scripts/inspect_review.py", alignment, report)
    meta = _run(tmp_path, *query, "--limit", "3", "--max-chars", "0")
    assert [w["rank"] for w in meta["windows"]] == [1, 2, 3]
    assert all("target" not in w and "source" not in w for w in meta["windows"])
    pick = meta["windows"][1]["id"]
    excerpt = _run(tmp_path, *query, "--window", pick, "--max-chars", "48")["windows"]
    assert len(excerpt) == 1 and excerpt[0]["id"] == pick and excerpt[0]["truncated"]
    assert 0 < sum(len(t) for side in ("source", "target") for t in excerpt[0][side]) <= 48
    assert "Unknown" in _run(tmp_path, *query, "--window", "invalid", ok=False)
    assert "limit" in _run(tmp_path, *query, "--limit", "100", ok=False)
    patched = _run(tmp_path, "corrections.py", alignment, edits, "--output", corrected)
    assert patched["locked_pairs"] > 0
    assert "different alignment" in _run(tmp_path, query[0], corrected, report, ok=False)
    final = _run(tmp_path, *build, "--artifacts-dir", "final", "--alignment-json-input", corrected)
    assert final["review"]["locked_pairs"] == patched["locked_pairs"]
    assert final["review"]["windows"] == 0 and final["complete"]


def test_skill_refuses_colliding_plans_and_alignment_inputs_before_writing(tmp_path):
    books = tmp_path / "books"
    demo(books)
    build = ("scripts/build_bilingual_epub.py", "--source-epub", books / "source.epub",
             "--target-epub", books / "target.epub", "--aligner", "length-rules", "--compact")
    for index, (argument, name) in enumerate((
        ("--slice-plan-json", "alignment.json"),
        ("--slice-plan-json", "alignment_report.json"),
        ("--alignment-json-input", "target_extraction.json"),
        ("--alignment-json-input", "review_queue.json"),
    )):
        out = tmp_path / f"run-{index}"
        out.mkdir()
        path = out / name
        before = (books / "alignment.json").read_bytes()
        path.write_bytes(before)
        message = _run(tmp_path, *build, "--artifacts-dir", out, argument, path, ok=False)
        assert "must not overwrite" in message
        assert list(out.iterdir()) == [path] and path.read_bytes() == before

    # A same-directory rebuild deliberately keeps this exact alignment snapshot.
    out = tmp_path / "reuse"
    out.mkdir()
    path = out / "alignment.json"
    path.write_bytes(before + b"\n ")
    result = _run(tmp_path, *build, "--artifacts-dir", out, "--alignment-json-input", path)
    assert result["complete"] and path.read_bytes() == before + b"\n "
