from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys

from lxml import html
import pytest

from benchmarks.demo import demo
from bookalign.align.path import encode
from bookalign.alignment_json import load_alignment_result, save_alignment_result
from bookalign.corrections import apply_corrections, apply_file
from bookalign.epub.reader import get_spine_documents, read_epub
from bookalign.review import review
from bookalign.review_html import write_review_html
from tests.test_decisions import _alignment, _case


def _edit(artifact, original):
    report = review(original)
    window, = report["windows"]
    return {"version": 1, "alignment_sha256": sha256(artifact.read_bytes()).hexdigest(),
            "stride": 32, "candidates": 5, "edits": [{
                "id": window["id"], "pairs": window["pairs"], "original": window["candidates"][0],
                "path": encode(_case().gold[0]),
            }]}


@pytest.mark.parametrize("bad", [
    "fingerprint", "wrong_version", "overlap", "empty", "unknown", "bounds", "original", "bad_type",
    "partial", "extra", "malformed", "zero", "crossing", "locked", "job", "settings",
])
def test_bad_patch_never_alters_input_or_creates_output(tmp_path, bad):
    alignment = _alignment()
    source = save_alignment_result(alignment, tmp_path / "input.json")
    patch = _edit(source, alignment)
    edit = patch["edits"][0]
    if bad == "fingerprint":
        patch["alignment_sha256"] = "wrong"
    elif bad == "wrong_version":
        patch["version"] = True
    elif bad == "overlap":
        patch["edits"].append(edit.copy())
    elif bad == "empty":
        patch["edits"].clear()
    elif bad == "unknown":
        edit["id"] = "window-111111"
    elif bad == "bounds":
        edit["pairs"] = [1, 8]
    elif bad == "original":
        edit["original"] = "2:1"
    elif bad == "bad_type":
        edit["path"] = []
    elif bad == "settings":
        patch["stride"] = False
    elif bad in ("locked", "job"):
        if bad == "locked":
            alignment.pairs[3].locked = True
        else:
            alignment.pairs[5].job_id = "another"
        save_alignment_result(alignment, source)
        patch["alignment_sha256"] = sha256(source.read_bytes()).hexdigest()
    else:
        edit["path"] = {"partial": "7:8", "extra": "8:9", "malformed": "?", "zero": "0:0 8:8",
                        "crossing": "2:3 6:-1 0:6"}[bad]
    before = source.read_bytes()
    edits = tmp_path / "changes.json"
    edits.write_text(json.dumps(patch))
    output = tmp_path / "applied.json"
    with pytest.raises(ValueError):
        apply_file(source, edits, output)
    assert source.read_bytes() == before
    assert not output.exists()


def test_manual_selection_locks_units_preserves_order_and_never_overwrites(tmp_path):
    alignment = _alignment()
    copy = deepcopy(alignment)
    source = save_alignment_result(alignment, tmp_path / "input.json")
    patch = _edit(source, alignment)
    result = apply_corrections(alignment, patch, alignment_sha256=patch["alignment_sha256"])
    assert alignment == copy
    assert all(p.locked for p in result.pairs)
    assert review(result)["windows"] == []
    for side in ("source", "target"):
        assert [id(s) for p in result.pairs for s in getattr(p, side)] == [
            id(s) for p in alignment.pairs for s in getattr(p, side)
        ]
    edits = tmp_path / "changes.json"
    edits.write_text(json.dumps(patch))
    for existing in (source, edits):
        with pytest.raises(ValueError, match="never replaced"):
            apply_file(source, edits, existing)
    for standalone in (False, True):
        output = tmp_path / f"fixed-{standalone}.json"
        script = Path(__file__).resolve().parents[1] / "skills/bookalign-labse/corrections.py"
        entry = [str(script)] if standalone else ["-m", "bookalign.corrections"]
        subprocess.run([sys.executable, *entry, str(source), str(edits), "--output", str(output)], check=True)
        assert load_alignment_result(output) == result
        with pytest.raises(ValueError, match="new output"):
            apply_file(source, edits, output)


def test_selected_range_can_review_continuous_drift_across_automatic_windows():
    alignment = _alignment()
    alignment.pairs = [deepcopy(p) for _ in range(5) for p in alignment.pairs]
    for i, pair in enumerate(alignment.pairs):
        pair.source[0].paragraph_idx = pair.target[0].paragraph_idx = i
    assert not review(alignment, stride=0)["windows"]
    report = review(alignment, stride=0, pair_range=(2, 21))
    window, = report["windows"]
    assert window["pairs"] == report["pair_range"] == [2, 21]
    assert window["reasons"] == ("manual",)
    patch = {"version": 1, "alignment_sha256": "x", "stride": 0, "candidates": 5,
             "pair_range": [2, 21], "edits": [{
                 "id": window["id"], "pairs": window["pairs"], "original": window["candidates"][0],
                 "path": "1:0 0:1 " + "1:1 " * 18,
             }]}
    new = apply_corrections(alignment, patch, alignment_sha256="x")
    assert new.pairs[:2] == alignment.pairs[:2] and new.pairs[22:] == alignment.pairs[21:]
    assert all(p.locked for p in new.pairs[2:22])
    for invalid in ([0, 33], [-1, 3], [1, 1], [False, 1], [4, 45], "1 4", [2, 20]):
        with pytest.raises(ValueError):
            apply_corrections(alignment, {**patch, "pair_range": invalid}, alignment_sha256="x")
    for split in ("locked", "job", "chapter"):
        copy = deepcopy(alignment)
        if split == "locked":
            copy.pairs[9].locked = True
        elif split == "job":
            copy.pairs[9].job_id = "new"
        else:
            copy.pairs[9].source[0].chapter_idx += 1
        with pytest.raises(ValueError, match="chapter"):
            review(copy, pair_range=(2, 21))


def test_portable_review_page_only_embeds_text_without_executable_markup(tmp_path):
    original = _alignment()
    original.pairs[0].source[0].text = '</script><img src="https://invalid" onerror="alert(1)"> & あ'
    original.pairs[1].source[0].raw_html = 'unused markup <script src="dangerous"></script>'
    artifact = save_alignment_result(original, tmp_path / "input.json")
    report = review(original)
    report["alignment_sha256"] = sha256(artifact.read_bytes()).hexdigest()
    page = tmp_path / "review.html"
    write_review_html(original, report, page)
    text = page.read_text(encoding="utf-8")
    assert "unused markup" not in text
    assert "innerHTML" not in text
    assert "__REVIEW_LOGIC__" not in text
    tree = html.fromstring(text)
    assert not tree.xpath("//*[@src or @href or @onerror]")
    assert len(tree.xpath("//script")) == 2
    data = json.loads(tree.get_element_by_id("data").text)
    assert data["windows"][0]["source"][0] == original.pairs[0].source[0].text
    assert data["windows"][0]["target"] == _case().target


def test_sample_books_to_review_to_corrected_epub(tmp_path):
    report = demo(tmp_path)
    assert report["usage"]["requests"] == 0 and len(report["windows"]) >= 1
    verified = json.loads((tmp_path / "checks.json").read_text())
    assert verified["draft"]["complete"] and verified["reviewed"]["complete"]
    assert not verified["epub"]["reviewed.epub"]["issues"]
    assert verified["reviewed"]["target"]["single_sided_units"] == 1
    assert verified["reviewed"]["source"]["single_sided_units"] == 1
    result = load_alignment_result(tmp_path / "reviewed.json")
    assert review(result)["locked_pairs"] >= 9
    markup = get_spine_documents(read_epub(tmp_path / "reviewed.epub"))[0][1].get_content().decode()
    for paragraph in _case().source + _case().target:
        assert markup.count(paragraph) == 1
    assert markup.index("白い自転車。") < markup.index("黒い革の靴。") < markup.index("黑色的皮鞋。")
    assert markup.index("小小的渔船。") < markup.index("归来的船夫。") < markup.index("静かな港町。")
    with pytest.raises(ValueError, match="empty demo directory"):
        demo(tmp_path)


@pytest.mark.skipif(not shutil.which("node"), reason="Optional offline JavaScript round-trip test")
def test_javascript_exports_and_imports_a_patch_the_python_cli_can_apply(tmp_path):
    demo(tmp_path)
    tree = html.fromstring((tmp_path / "review.html").read_text(encoding="utf-8"))
    script = tree.xpath("//script[not(@type)]")[0].text
    subprocess.run(["node", "--check", "-"], input=script, encoding="utf-8", check=True)
    data = json.loads(tree.get_element_by_id("data").text)
    expected = json.loads((tmp_path / "example-edits.json").read_text())
    logic = Path(__file__).resolve().parents[1] / "bookalign/review_patch.js"
    program = """
const assert = require('node:assert/strict');
const {readPatch, makePatch} = require(process.argv[1]);
const [data,patch] = JSON.parse(require('node:fs').readFileSync(0, 'utf-8'));
const choices = readPatch(data,patch);
assert.throws(() => readPatch(data,{...patch,alignment_sha256:"other"}));
assert.throws(() => readPatch(data,{...patch,edits:[...patch.edits,...patch.edits]}));
assert.throws(() => readPatch(data,{...patch,edits:[{...patch.edits[0],path:"1:1"}]}));
const out = makePatch(data,choices);
assert.deepEqual(out,patch);
const selected = {...data, pair_range:data.windows[0].pairs, windows:[data.windows[0]]};
const one = makePatch(selected,new Map([[selected.windows[0].id,selected.windows[0].candidates[0]]]));
assert.deepEqual(one.pair_range,selected.pair_range);
assert.deepEqual(makePatch(selected,readPatch(selected,one)),one);
assert.throws(() => readPatch(data,one));
console.log(JSON.stringify(out));
"""
    js = subprocess.run(["node", "-e", program, str(logic)], input=json.dumps([data, expected]),
                        encoding="utf-8", check=True, capture_output=True)
    imported = tmp_path / "imported.json"
    imported.write_text(js.stdout)
    restored = apply_file(tmp_path / "alignment.json", imported, tmp_path / "again.json")
    assert restored == load_alignment_result(tmp_path / "reviewed.json")
