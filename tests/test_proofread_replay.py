"""Reproduce the recorded Gemini and LaBSE results, without using either service."""

import json
import re

from lxml import html
import pytest

from benchmarks.proofread_eval import RECORDS, RecordedLaBSE, run
from bookalign.alignment_json import load_alignment_result
from bookalign.corrections import apply_file
from bookalign.gemini import GeminiBackend
from bookalign.parallel import import_pairs


def test_full_offline_replay_and_human_choice_roundtrip(tmp_path, monkeypatch):
    def offline(*args):
        pytest.fail("Offline evaluation attempted network inference")

    monkeypatch.setattr(GeminiBackend, "decide", offline)
    result = run(tmp_path)
    assert all(s["sent"] == 0 for s in result.values())
    records = {json.loads(line)["key"] for line in (RECORDS / "answers.jsonl").read_text().splitlines()}
    used = {entry["key"] for path in tmp_path.glob("*/report.json")
            for entry in json.loads(path.read_text())["requests"]}
    assert records == used and len(used) == 64

    short = result["short"]
    assert (short["requests"], short["recorded_tokens"]) == (26, 16853)
    assert sum(c["original_wrong"] for c in short["cases"]) == 6
    assert sum(c["suggestions"] for c in short["cases"]) == 2
    assert sum(c["alternatives"] for c in short["cases"]) == 4
    assert sum(not c["original_wrong"] and c["review_windows"] > 0 for c in short["cases"]) == 3
    assert all(c["candidates_exact"] for c in short["cases"])
    for name, count in (("clock-swapped", 2), ("harbor-swapped", 4)):
        assert result[name]["right_neighbor"] == count
        assert result[name]["status"] == {"hold": count}
        doc = html.fromstring((tmp_path / name / "review.html").read_text(encoding="utf-8"))
        data = json.loads(doc.get_element_by_id("data").text)
        assert data["coverage"]["unchecked_pairs"] == count and not data["windows"]
        assert all(c["preview"]["neighbor"] for c in data["chapters"])
    for name, mistakes, tokens in (("length", 14, 14345), ("labse", 1, 5089)):
        folder = tmp_path / name
        assert result[name]["recorded_tokens"] == tokens
        sampled = result[f"{name}-drift"]
        assert sampled["unchecked_pairs"] == 3 and sampled["requests"] == result[name]["requests"] - 1
        assert sampled["expanded_batches"] == (1 if name == "length" else 0)
        assert sampled["recorded_tokens"] == (13902 if name == "length" else 4775)
        assert sampled["after"] == result[name]["after"]
        full_report, partial_report = (json.loads((d / "report.json").read_text())
                                       for d in (folder, tmp_path / f"{name}-drift"))
        assert {r["key"] for r in partial_report["requests"]} < {r["key"] for r in full_report["requests"]}
        assert partial_report["inventory"]["complete"] and partial_report["follow_drift"]
        for side in ("source", "target"):
            assert result[name]["before"][f"{side}_errors"] == mistakes
            assert result[name]["after"][f"{side}_errors"] == 0
        restored = apply_file(folder / "alignment.json", folder / "example-edits.json", folder / "checked.json")
        assert restored == load_alignment_result(folder / "reviewed.json")
        plain = import_pairs(folder / "simple.epub")
        assert [(p.locked, len(p.source), len(p.target)) for p in plain.pairs] == [
            (p.locked, len(p.source), len(p.target)) for p in restored.pairs
        ]
        assert (folder / "source_layout.epub").is_file()
    flags = json.loads((tmp_path / "labse/report.json").read_text())
    change, = [w for w in flags["windows"] if "alternative_path" in w]
    assert change["candidates"] == ["1:3"] and change["alternative_path"] == "1:2 0:1"
    assert change["trace"][0]["advance"] == "1:1 0:1"
    with pytest.raises(ValueError, match="new or empty"):
        run(tmp_path)
    with pytest.raises(ValueError, match="extraction changed"):
        RecordedLaBSE().align(["different"], ["example"])


def test_records_contain_only_model_decisions_usage_and_fingerprints():
    for line in (RECORDS / "answers.jsonl").read_text().splitlines():
        item = json.loads(line)
        assert set(item) == {"key", "model", "answers", "input_tokens"}
        assert item["model"] == GeminiBackend.model
        assert re.fullmatch("[0-9a-f]{64}", item["key"])
        assert type(item["input_tokens"]) is int and 0 < item["input_tokens"] <= GeminiBackend.max_tokens_per_request
        for name, answer in item["answers"].items():
            assert re.fullmatch(r"chapter|[crst]\d+", name)
            if answer["type"] == "noul":
                assert set(answer) == {"type", "noul"} and 0 <= answer["noul"] <= 1
            else:
                assert set(answer) == {"type", "choice", "probabilities"} and answer["type"] == "choice"
                assert answer["choice"] in answer["probabilities"]
                for k, p in answer["probabilities"].items():
                    assert re.fullmatch(r"[stc]\d+(_\d+)?|gap|unsure|none", k)
                    assert 0 <= p <= 1
