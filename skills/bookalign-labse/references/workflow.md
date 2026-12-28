# Targeted inspection and failure handling

Use small samples when a chapter plan has unmatched jobs, large size discrepancies or suspicious transitions. For builds, the [production workflow](production-workflow.md) validates coverage and generates the local review queue automatically.

## Import pattern

```python
import sys
from pathlib import Path

SKILL_ROOT = Path("<skill-root>")
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

import api
import service
from align.length import LengthAligner
```

## Inspect before alignment

Prefer these APIs during review:

- `service.list_book_chapters(extraction)`
- `service.get_chapter_preview(extraction, chapter_id)`
- `service.get_chapter_structure(extraction, chapter_id)`
- `service.search_book_text(extraction, query)`
- `service.detect_book_features(extraction)`
- `service.detect_chapter_anomalies(extraction)`

Review for:

- table-of-contents anomalies
- heavy footnote density
- suspiciously short or long chapters
- chapters dominated by retained paratext
- chapter boundaries that do not line up with expected structure

### Chapter-consistency self-check

Run this before trusting chapter matching:

1. Call `service.list_book_chapters(...)`.
2. Inspect visible openings with `service.get_chapter_preview(...)`.
3. Confirm heading candidates with `service.get_chapter_structure(...)`.
4. Compare those results against a direct sample from `extraction.sentence_segments` or `service.sample_sentences(...)`.

You are checking whether:

- the chapter preview and the first sentence records describe the same body section
- notes, chronology, commentary, or preface residue were merged into the same visible chapter bucket
- paragraph or section indexing appears to reset inside one `chapter_id`

If these views disagree, stop and inspect spine documents or raw text before aligning.

### Detect chapter-number drift explicitly

Some EPUBs expose chapter ids that are offset from the visible chapter numbering because contents, chronology, prefaces, translator notes, or split front matter occupy earlier spine entries.

Use this quick drift check before trusting automatic chapter suggestions:

1. Call `service.list_book_chapters(...)` on both books.
2. Inspect the first few candidate body chapters with `service.get_chapter_preview(...)`.
3. Compare the visible heading text inside the preview with the chapter id.
4. Confirm suspicious cases with `service.get_chapter_structure(...)`.

Common drift patterns:

- `chapter-iii` contains visible heading text `CHAPTER I`
- a translated chapter id like `第三章` contains visible heading text `第二章`
- `kind_guess` remains `unknown` even when the chapter is clearly contents, chronology, or preface-like material

If you see this pattern, do not align the first suggested match immediately. Inspect adjacent chapter ids on both sides and choose the first pair whose visible body text actually lines up.

### Suggest matches, then align locally

Use:

```python
matches = service.suggest_chapter_matches(source, target)
```

These are legacy raw suggestions. Use `plan.py` to create a structured plan for production. A local sample can run directly on a chapter pair.

```python
alignment = service.align_chapter_pair(
    source, target, source_chapter_id, target_chapter_id,
    granularity="paragraph", aligner=LengthAligner(rules=True),
)
summary = service.get_alignment_summary(alignment)
sample = service.get_aligned_pairs(alignment, offset=0, limit=3)
```

## Review patterns

Check `service.inspect_alignment` for one-sided counts and `service.list_builder_warnings` for writeback problems. For production jobs, use the ranked queue before opening individual records. Use `service.review_unaligned_segments` when a complete local inventory of leftover blocks is specifically needed. Its joined texts can be very long.

For a suspicious pair, read `service.get_alignment_block_text(alignment, pair_id)` and a few surrounding records from `service.get_chapter_text(..., offset=..., limit=...)`. Find repeated passages with `service.locate_text`. Use `service.resolve_cfi` or `service.extract_text_by_cfi` for exact positions. Correct bad chapter boundaries in the plan before changing the path inside a window.

CPU scores are in-band path cost differences. Bertalign usually emits 1.0 as a placeholder. Neither estimates the probability of a correct translation.

## Rule APIs

Use:

- `service.register_rule(rule_type, rule_content, scope="project")`
- `service.test_rule(rule_type, rule_content, sample_input)`
- `service.list_rules(rule_type=None)`
- `service.explain_rule_hit(extraction, chapter_id, rule_id)`

Supported rule types:

- `note_detection`
- `poetry_segmentation`
- `chapter_boundary`
- `paratext_classification`
- `sentence_split_override`
- `inline_cleanup`

This registry validates and explains rules in memory. It does not inject a registered rule into extraction. The built-in structural signals used by `length-rules` are separate.

## Failure handling

- For an unreadable book, check the path and EPUB structure before alignment.
- For an unavailable backend, see [runtime checks](tooling.md). No model or token is required for the CPU draft.
- For repeated one-sided runs or mismatched chapter openings, inspect neighboring headings and spine documents. Check for a shifted preface, commentary or sections split differently between editions.
- For an inventory mismatch, regenerate the plan using the exact editions. Preserve the previous plan and any confirmed patches for comparison.
- For link issues, check `epub_audit.json` and inspect the named XHTML. A clean audit cannot verify translation quality or every aspect of EPUB conformance.
