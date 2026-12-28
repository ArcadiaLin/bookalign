# Build and review a bilingual EPUB

Run commands from a work directory. Replace `SKILL` with the absolute path to this installed skill. Use the same book files and language codes throughout. Choose new paths for plans, drafts and reviewed editions.

## Plan chapter slices

```sh
python SKILL/plan.py original.epub translation.epub --source-lang ja --target-lang zh --output slices.json --extract-dir extracts
```

The summary counts jobs, flagged pairs and unmatched chapters. Inspect the corresponding rows in `slices.json`. Check `possible_paratext` and `uneven_paragraph_counts` near volume changes, a translator's introduction or an appendix. `heuristic_score` ranks matches. It cannot verify their meaning. See [drift checks](workflow.md) for small targeted samples.

Keep both inventory IDs from the generated plan. Edit `jobs` in reading order and resolve `unmatched` entries at the indicated `before_job` positions. Only `jobs` controls execution. The build checks both inventories again. Use `--keep-unmatched` when the skipped chapters are known extras to retain.

An example fragment of `jobs` for an extra preface and a split chapter follows.

```json
[
  {
    "job_id": "preface",
    "granularity": "paragraph",
    "target": {"chapter_id": "preface"},
    "retain_reason": "translator_preface"
  },
  {
    "job_id": "first",
    "granularity": "paragraph",
    "source": {"chapter_id": "chapter-1", "start_para": 0, "end_para": 25},
    "target": {"chapter_id": "chapter-1a"}
  },
  {
    "job_id": "second",
    "granularity": "paragraph",
    "source": {"chapter_id": "chapter-1", "start_para": 26},
    "target": {"chapter_id": "chapter-1b"}
  }
]
```

- Use IDs from the corresponding extraction. Paragraph bounds are zero-based and inclusive. Omitting both selects a whole chapter. Keep job IDs unique. Overlapping and reversed slices are invalid.
- A one-sided job requires `retain_reason`. Use `exclude_note_like: true` on one side to keep its note-like segments outside the aligner. Keep `include_retained` at its default of true for accompanying material.
- If the edition, extraction settings or chapter IDs changed, regenerate the plan. Recheck any custom splits. For a deliberate partial preview, include only the selected jobs and pass `--allow-partial` to the build.
- To check your edits before loading a model, call `slices.inspect_slice_plan(source, target, plan)` with `BookExtraction` objects. The high-level build checks again after alignment.

## Build locally

```sh
python SKILL/scripts/build_bilingual_epub.py --source-epub original.epub --target-epub translation.epub --source-lang ja --target-lang zh --slice-plan-json slices.json --aligner length-rules --artifacts-dir draft --compact
```

`length` uses paragraph lengths, `length-rules` adds structure and punctuation, and `length-anchors` also uses rare shared words or characters. All three use the CPU. Compare on the same slices before adopting lexical anchors for a new language pair.

For LaBSE, prepare an explicit local model and dependencies as described in [tooling](tooling.md). Choose `--aligner bertalign --model-backend local --model-name /path/to/LaBSE --device cpu` or a verified CUDA device. To place translations inline, generate a separate plan with `--granularity sentence`, then build with Bertalign and `--writeback-mode inline`.

The default `source_layout` builder writes translations beneath the original paragraphs and keeps notes and extra translated material in appendices. `--layout-direction source` retains the source reading direction. `--builder-mode simple` creates a paired-text layout with plain-text appendices for retained source and target content. Use the source layout to preserve footnote links. For troubleshooting use `--emit-translation-metadata`.

## Read the outputs

| Artifact | Purpose |
| --- | --- |
| `alignment_report.json` | Counts, score kind, coverage and local review summary |
| `epub_audit.json` | Local link and ID issues in the output |
| `slice_manifest.json` | Jobs, retained extras and inventory gaps, or the reused alignment path |
| `review_queue.json` | Ranked windows and candidate paths, without book text |
| `review_queue.html` | Offline editor containing excerpts |
| `review.html` | Legacy static diagnostics and sample pairs |
| `source_extraction.json`, `target_extraction.json`, `alignment.json` | Private working data for inspection and rebuilding |
| `bilingual.epub`, `preview.epub` | Complete build or explicitly allowed partial preview |

If `review.available` is false, inspect its reason. For example, split a cross-chapter pair into separate jobs before retrying. Do not infer a clean review from a missing queue. A nonempty `epub_issues` requires investigation even if the build returned success.

## Read a bounded excerpt

```sh
python SKILL/scripts/inspect_review.py draft/alignment.json draft/review_queue.json --limit 3 --max-chars 0
python SKILL/scripts/inspect_review.py draft/alignment.json draft/review_queue.json --offset 0 --limit 1 --max-chars 1200
```

Use `--window` with a returned ID to revisit a window. At most five windows are shown at once. The text budget is shared among source and target segments per window. A truncated or unusually large window may show metadata alone. Inspect the local page before deciding in such cases. Candidate zero is the current path. In `1:2 1:0` one original unit maps to two translated units and the next has no translation.

## Apply human decisions and rebuild

Open `draft/review_queue.html` locally. Export confirmed changes as `edits.json`. A page can re-import earlier choices for the same alignment. Rebuild with exactly one of `--alignment-json-input` and `--slice-plan-json`.

```sh
python SKILL/corrections.py draft/alignment.json edits.json --output reviewed.json
python SKILL/scripts/build_bilingual_epub.py --source-epub original.epub --target-epub translation.epub --source-lang ja --target-lang zh --alignment-json-input reviewed.json --artifacts-dir final --compact
```

The patch must match the original bytes, windows and paths. It can regroup existing units. It cannot replace text. Confirmed windows become locked and later reviews skip them. To undo, return to the earlier JSON and omit the unwanted choices. Check coverage and local links again.

## Optional decision review

Regenerate a queue with `python SKILL/review.py draft/alignment.json --output local.json --html local.html`. This runs offline. Use `--dm replay --cache-dir decisions` for existing cached responses. Cache misses remain unresolved.

For a long shift crossing automatic windows, add `--pair-range 2 21` to inspect just pairs 2 through 20 (zero based, exclusive stop, up to 32 consecutive pairs). Stay within one unlocked chapter and slice. After a correction, obtain fresh indices from the new alignment.

Use `--mode audit` to check existing pairings with a single yes/no question per window. Up to four windows share a request. Use `--audit-batch-size 1` for separate contexts. The cache matches entire batches. With recorded answers, pass `--flags-only` to `scripts/inspect_review.py` to see just disagreements or proposed changes. Check unanswered windows separately and sample agreements. Audit never proposes changes. Use `--mode links` or `--mode paths` for suggestions.

Only when the user has approved sharing selected passages with TypeSafe and a spending cap, use `--dm jev` with `TYPESAFE_API_KEY` in the environment and explicit `--max-requests`, `--max-input-tokens` and `--max-usd`. These limits apply to one invocation. Do not loop to bypass them. The conservative token reserve can stop a run early. Record `usage`. Treat suggested links and paths as advice and leave conflicts open. A DM response never changes the alignment by itself.
