"""Command-line entry point for bilingual EPUB generation."""

from __future__ import annotations

import argparse
from pathlib import Path

from bookalign.align.bertalign_adapter import BertalignAdapter
from bookalign.align.length import LengthAligner
from bookalign.pipeline import run_bilingual_epub_pipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='bookalign',
        description='Align an original EPUB and its translation, then build a bilingual EPUB for side-by-side reading.',
    )
    parser.add_argument('source_epub', help='Source EPUB path, usually the original-language book.')
    parser.add_argument('target_epub', help='Target EPUB path, usually the translated book.')
    parser.add_argument('output_epub', help='Output bilingual EPUB path.')
    parser.add_argument('--source-lang', default='ja', help='Source language code. Default: ja')
    parser.add_argument('--target-lang', default='zh', help='Target language code. Default: zh')
    parser.add_argument(
        '--aligner', choices=('bertalign', 'length', 'length-rules'), default='bertalign',
        help='Bertalign sentences (default) or offline CPU paragraphs, with optional rules.',
    )
    parser.add_argument(
        '--builder-mode',
        default='source_layout',
        choices=('simple', 'source_layout'),
        help='EPUB builder mode. Default "source_layout" writes translations back into the source EPUB structure.',
    )
    parser.add_argument(
        '--writeback-mode',
        default='paragraph',
        choices=('paragraph', 'inline'),
        help='Source-layout writeback strategy. "inline" rewrites source paragraphs sentence-by-sentence.',
    )
    parser.add_argument(
        '--chapter-match-mode',
        default=None,
        choices=('structured', 'raw'),
        help='Chapter matching strategy. Default: structured.',
    )
    parser.add_argument(
        '--alignment-json-input',
        type=Path,
        help='Load a previously saved alignment JSON and skip chapter matching / Bertalign.',
    )
    parser.add_argument(
        '--alignment-json-output',
        type=Path,
        help='Save the freshly computed alignment result to JSON for later builder-only tests.',
    )
    parser.add_argument(
        '--layout-direction',
        default='horizontal',
        choices=('horizontal', 'source'),
        help='Output reading direction for source-layout EPUBs. Default keeps the merged book horizontal.',
    )
    parser.add_argument(
        '--emit-translation-metadata',
        action='store_true',
        help='Emit debug metadata attributes on injected translation paragraphs.',
    )
    parser.add_argument(
        '--disable-vertical-punctuation-normalization',
        action='store_true',
        help='Keep vertical-form punctuation in target text even when output layout is horizontal.',
    )
    parser.add_argument(
        '--enable-local-realign',
        action='store_true',
        help='Detect suspicious alignment windows and retry them with more conservative Bertalign settings.',
    )
    parser.add_argument(
        '--model-name',
        default='sentence-transformers/LaBSE',
        help='SentenceTransformer model name or local path for Bertalign. Default: sentence-transformers/LaBSE',
    )
    parser.add_argument(
        '--device',
        default='cuda',
        help='Torch device for Bertalign. Default: cuda',
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    aligner = None
    if args.alignment_json_input is None and args.aligner != 'bertalign':
        if args.writeback_mode == 'inline' or args.enable_local_realign:
            parser.error('Length alignment operates on paragraphs. Use --writeback-mode paragraph without --enable-local-realign.')
        aligner = LengthAligner(rules=args.aligner == 'length-rules')
    elif args.alignment_json_input is None:
        aligner = BertalignAdapter(
            model_name=args.model_name,
            device=args.device,
            src_lang=args.source_lang,
            tgt_lang=args.target_lang,
        )
    alignment = run_bilingual_epub_pipeline(
        source_epub_path=Path(args.source_epub),
        target_epub_path=Path(args.target_epub),
        output_path=Path(args.output_epub),
        source_lang=args.source_lang,
        target_lang=args.target_lang,
        extract_mode='filtered_preserve',
        builder_mode=args.builder_mode,
        chapter_match_mode=args.chapter_match_mode,
        alignment_json_input_path=args.alignment_json_input,
        alignment_json_output_path=args.alignment_json_output,
        writeback_mode=args.writeback_mode,
        layout_direction=args.layout_direction,
        emit_translation_metadata=args.emit_translation_metadata,
        normalize_vertical_punctuation=not args.disable_vertical_punctuation_normalization,
        enable_local_realign=args.enable_local_realign,
        aligner=aligner,
    )
    print(f'Generated {args.output_epub} with {len(alignment.pairs)} aligned pairs.')


if __name__ == '__main__':
    main()
