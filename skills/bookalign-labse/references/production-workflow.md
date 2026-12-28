# Build and review a bilingual EPUB

Run commands from a work directory. Replace `SKILL` with the absolute path to this installed skill. Use the same book files and language codes throughout. Choose new paths for plans, drafts and reviewed editions.

## Plan chapter slices

```sh
python SKILL/plan.py original.epub translation.epub --source-lang ja --target-lang zh --output slices.json --diagnostics structure.json --html structure.html --extract-dir extracts
```

Read `structure.json` before loading an aligner. Review high-priority findings first. Check note ownership, numbered chapter starts and neighboring files before accepting a split. Locations are [spine], [spine, paragraph] or [spine, first, last], zero-based and inclusive. Job numbers start at 1. The HTML contains private excerpts. Only request full extracts when useful.

```sh
python SKILL/plan.py original.epub translation.epub --source-lang ja --target-lang zh --check-plan edited.json --diagnostics recheck.json --html recheck.html
```

Rechecking reads the current jobs and ignores stale flags. Use new report filenames. A complete inventory can still pair notes with a chapter. Treat gaps in numbering and length outliers as evidence for investigation. Check `notes` for incomplete scans and inspect `printed_gap` before considering restoration in a reading edition.

Only unresolved candidate seams with weak lexical support and isolated length outliers qualify for optional DM review. Inspect `decision.samples`, `planned_questions` and `planned_requests` offline. Each question can send up to four excerpts of up to 96 characters each. Apply the [remote review limits](#optional-decision-review) before any live call. A response never edits the plan.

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

## Rebuild complete numbered sequences

If file boundaries split multiple chapters and both books have the same consecutive chapter numbers in each volume, try this offline step in a new directory.

```sh
python SKILL/rechapter.py original.epub translation.epub --source-lang es --target-lang zh --output-dir working
python SKILL/plan.py working/source.epub working/target.epub --source-lang es --target-lang zh --check-plan working/slices.json --diagnostics working/check.json --html working/check.html
```

Check volume restarts and the first and last paragraphs on both sides of every seam. In `working/chapters.json`, each `original_ranges` item lists the original spine, first paragraph and last paragraph, all zero-based and inclusive. Use **both working EPUBs** and `working/slices.json` for the draft. Use those same books for subsequent checks and typesetting. Preserve all originals and private output files locally.

Recognition covers standalone Chinese chapter numbers and numbered Chapter and Capítulo headings. Numbering must start at one, without gaps. Reflow is limited to simple XHTML with optional JPEG or PNG images. Only books that need new boundaries are reflowed. On ambiguous volume boundaries, links or notes in material that needs reflow, inspect the original slices manually. Matching chapter numbers still need a content check.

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

For Gemini, the offline equivalent is `--dm gemini-replay`. Try an existing cache before making a paid request.

```sh
python SKILL/review.py draft/alignment.json --mode cascade --dm gemini-replay --cache-dir decisions --output cascade.json --html cascade.html
python SKILL/scripts/inspect_review.py draft/alignment.json cascade.json --below-agreement 0.5 --limit 3 --max-chars 0
```

`cascade` screens first, then asks for detailed translation choices when the probability of agreement is below 0.5. `--followup-batch-size` controls how many suspects share a request (1–4, default 1). Low-confidence `alternative_path` entries only support human comparison. They appear alongside flags and suggestions with `--flags-only`. For a cheaper first pass use `audit` and sort by `--below-agreement`. Check `unscored` and missed follow-ups separately.

Send passages only with user authorization for the provider, material and spending limit. Use `--dm gemini` with `GEMINI_API_KEY` or an explicit `--env-file path/to/.env` for Google Gemini Decision 1. The file may specify the pinned model and Google Decisions endpoint or an optional `GEMINI_PROXY`. For Jev use `--dm jev` with `TYPESAFE_API_KEY` in the environment. Keep keys out of commands, artifacts and messages.

Set `--max-requests`, `--max-input-tokens` and `--max-usd` within the agreed limits. Each call reserves a full context (262,144 tokens for Gemini, 65,536 for Jev) until usage is known. If a cap cannot cover the reserve, report that no new request is possible under that cap. Both steps share one invocation's budget. Do not loop to bypass it. Report new requests, input tokens, estimated cost, cache hits and any unconfirmed reservations separately. A DM response never changes the alignment by itself.


## Proofread an existing alignment

Start from a native alignment JSON, including earlier Bertalign or LaBSE output. Keep the original file and its book pair. The following commands run locally. Replace SKILL with the unpacked skill directory.

```sh
python SKILL/proofread.py draft/alignment.json --focus --output plan.json --html plan.html
python SKILL/scripts/inspect_review.py draft/alignment.json plan.json --chapters-only --limit 3
python SKILL/proofread.py draft/alignment.json --dm gemini-replay --cache-dir decisions --output proof.json --html proof.html
python SKILL/scripts/inspect_review.py draft/alignment.json proof.json --below-agreement 0.5 --max-chars 0 --limit 3
```

- Default planning uses no provider. A replay needs the corresponding cache. A miss leaves an unchecked range. With explicit permission and an agreed budget, use the live provider settings from the previous section. Both chapter excerpts and row questions can contain manuscript text. Review HTML also contains text.
- With both original EPUBs, add `--books source.epub target.epub` to the local plan. This checks the entire native inventory even for a narrow selection. Report `coverage.missing_body_paragraphs` independently of model checks. In `inventory`, spine and paragraph ranges are zero-based and include the last paragraph. Inspect the edition and selection before treating a gap as an intentional omission.
- Only when all missing documents should be kept separately, run `python SKILL/parallel.py retain-unmatched draft/alignment.json --books source.epub target.epub --output retained.json`. This preserves pairings and locks, rejects partial paragraphs and gaps in paired documents, and verifies full body coverage. Start a new review from that copy. If any missing material needs alignment, revisit the slice plan.
- Start with `--scope chapters` to screen section correspondence. Inspect `coverage.check_first`, one-sided counts and neighbor probabilities. Hold a questionable chapter for re-planning. Do not move it in a row patch. Chapters are contiguous parts of spine documents bounded by jobs, human locks and the selected range.
- Full mode checks chapters and then rows. Use `--scope rows --pair-range START STOP` after verifying both sides of that range. The end is exclusive and the first pair is zero. The range can exceed 32 pairs and may include several separately checked chapters. Keep enough context on both sides. `--focus` limits screening to local risks and samples. It can miss long shifts. Omit it for a full pass.
- To reuse full-pass batches, choose `--follow-drift` instead of fixed `--focus`. It checks entire batches that cover risks and sample midpoints. If a low-agreement run with a score below 0.5 reaches an unscreened edge, it schedules one neighboring batch on that side. This can expose more text than fixed sampling. Restrict the permitted interval with `--pair-range`. Report `coverage.expanded_batches` separately. Keep the exact same range, grain, batch size and provider to reuse row checks when switching to a full pass.
- Default `--level paragraph` projects sentence alignments onto shared paragraph boundaries. To inspect a large group more closely, use `--level unit` on the original range. The two cursors advance on reciprocal choices. Ambiguous links or unverified edges leave an open question. Never use a reported advance as approval. The editor translates a closed proposal back to the original unit counts.
- Report `screened_pairs`, `unchecked_pairs`, `unanswered_followups` and retained inventories separately. Repeat with identical inputs and cache to reuse completed judgments within a new authorized budget. An empty window list can mean the budget ran out or chapter checks are pending.
- Use the existing correction and rebuild commands for native results. External data can enter via `python SKILL/parallel.py import input.jsonl --source-lang en --target-lang zh --output draft/alignment.json`. Each record has `source` and `target` strings or ordered arrays, an optional repeated chapter label `chapter` and optional `locked` flag. Use null for a gap. A headerless two-column TSV can separate chapters with blank rows. A simple paired EPUB is also accepted. Never infer strict alternation from an arbitrary layout.
- For external text use `python SKILL/parallel.py export reviewed.json --output reviewed.jsonl` or a new `.epub` destination. Native JSON preserves more information than text interchange. External pairs lack original EPUB locations.

## Typeset a reading edition

Check both jobs flagged `review_continuation` in a paragraph plan. Read the last paragraph before the proposed split, the first one after it and the next chapter title. Keep the original document coordinates and separate job IDs. If a draft pairs the next chapter with the continuation, repair the slice plan and realign first. The reading plan marks the following part with `continues_previous`. Both parts share one heading and one note page.

If an isolated printed note has no callout, `edition.py plan --restore-printed-notes` can check for a unique word with the same ruby reading between consecutive neighbors. Verify the coordinates in `restored_references` before building. Ambiguous matches remain errors. This option leaves the input EPUBs unchanged.

Use the original EPUBs and a native alignment JSON with verified paragraph locations. The reading edition projects sentence pairs onto full paragraphs. Adjacent documents on one side may share one chapter on the other. Explicit note targets and unique printed star labels become chapter footnotes with backlinks. Other unpaired documents remain available as appendices or source materials.

```sh
python edition.py plan original.epub translation.epub draft/alignment.json --output edition.json
python edition.py build original.epub translation.epub draft/alignment.json --plan edition.json --output reading.epub --report typesetting.json --html reading.html
```

- Check `metadata`, `pages` and `review.cases`. Give single-language essays the role `appendix` and source plates or colophons the role `reference`. Keep the notes index. Supply an optional JPEG or PNG with `--cover`.
- Each chapter row contains the ordered zero-based paragraph numbers on both sides. Only regroup adjacent units within one unlocked section. Preserve original order, headings, scene boundaries and the complete paragraph inventory, including intentional single-sided material.
- Optional chapter `layout` entries bind to a full existing `row`. Use `style` of `title` for the opening bilingual group or `verse` for verse. Supply a plain text `note` for a verified edition difference. Example `{"row":[[1,2],[3]],"join":{"source":[2]}}` runs paragraph 2 into paragraph 1 for display only. Check both sides before joining.
- Both stages are offline by default. Only when authorized, add `--dm gemini --env-file .env --max-requests 2 --cache-dir edition-cache` to the planning command. This mode sends counts and structural signals only. For a local replay use `--dm gemini-replay --cache-dir edition-cache`. Inspect the evidence in the originals. To approve a verified proposal, set its case's `accept` to `true`. Leave unresolved choices pending. Promotion isolation requires explicit coordinates from `archive_candidates` in `archive`; no DM answer authorizes removal.
- Review `counts`, `accepted_suggestions`, `archived`, `flattened_inline_tags` and `links`. Test the actual reading experience, note returns and any ebook-specific formatting. Keep books, HTML, plans and reports local. The HTML embeds the entire edition.
