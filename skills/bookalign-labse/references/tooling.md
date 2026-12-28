# Runtime and tools

Use the Python environment already selected for the project, or an installed Python 3.12+ with the three core packages. Resolve paths relative to the installed skill for scripts and relative to the user's work directory for artifacts. The examples below use `SKILL` as a placeholder for the skill directory.

## Check a new environment

```sh
python SKILL/scripts/check_environment.py --core-only --json
python SKILL/scripts/smoke_test.py --json
```

`offline_ready` checks Python and module discovery for `ebooklib`, `lxml` and `pysbd`. The smoke test creates two temporary EPUBs, extracts them, searches text and runs the actual CPU aligner. Run it when verifying installation or diagnosing an import problem.

For a standalone installation with uv and no existing environment, run commands in a new work directory. Replace the final path with the actual skill path.

```sh
uv run --python 3.12 --no-project --with "ebooklib>=0.20" --with "lxml>=5" --with "pysbd>=0.3.4" python SKILL/scripts/smoke_test.py --json
```

The first install may need network access. An installed environment can process books offline. For a repository checkout, `uv sync --locked` installs the core from its lockfile. Use `uv run --locked python` with the corresponding script path.

## Optional LaBSE

Run `python SKILL/scripts/check_environment.py --model-path /path/to/LaBSE --json` if requested. Without `--model-path` or `--core-only`, the script checks common local directories including cached snapshots. It can import Torch and inspect CUDA. It does not load model weights.

| Recommendation | Interpretation |
| --- | --- |
| `missing_core` | Check Python and the core packages. |
| `length-rules` | Local paragraph alignment is available. Pass `--aligner length-rules` explicitly. |
| `local_cpu` or `local_cuda` | Local dependencies and model files were detected. Verify the selected path on a small job. |

For an existing BookAlign checkout use `uv run --locked --group align python` for Bertalign. Prefer a verified local directory. A registry name may trigger a download. CPU inference on a local model needs the same optional dependencies. If an explicitly selected backend is missing, identify the missing prerequisite and finish independent inspection work.

`hf_token_present` and `proxy_env` report presence only. Hugging Face inference sends passages off the machine. Use it only when requested and authorized. The vendored Bertalign path still needs local numerical dependencies. Do not print API keys, proxy values or endpoint credentials.

## Commands and imports

- [Production](production-workflow.md) covers `plan.py`, `scripts/build_bilingual_epub.py`, `scripts/inspect_review.py`, `review.py` and `corrections.py`.
- `python SKILL/scripts/epub_debug_report.py --book book.epub` samples extraction for a Markdown audit containing text. Keep it local.
- Use `api` for extraction, `service` for inspection and `slices` for explicit plan checks. See the [API reference](api-reference.md).
- Legacy aliases `list_extracted_chapters`, `get_extracted_segments` and `list_warnings` correspond to `list_book_chapters`, `get_chapter_text` and `list_builder_warnings`.

## Repository validation

Run these in the repository checkout when editing shared code.

```sh
uv run --locked python scripts/sync_skill_core.py --check
uv run --locked --group dev python -m pytest tests skills/bookalign-labse/tests -q
```
