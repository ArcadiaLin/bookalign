"""Recover print structure and note relationships from the two original EPUBs."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
import re
from urllib.parse import unquote, urljoin, urlsplit

from lxml import etree

from bookalign.api import extract_book
from bookalign.epub.extractor import is_plate_caption, note_container, reciprocal_notes
from bookalign.epub.reader import get_metadata, get_spine_documents, read_epub
from bookalign.models.types import AlignmentResult
from bookalign.slices import inspect_alignment_side

type Position = tuple[int, int]
EPUB = "http://www.idpf.org/2007/ops"
_MARK = re.compile(r"^([＊*][〇零一二三四五六七八九十百千0-9０-９]+)")
_SYMBOL = re.compile(r"[\[【（(〔［〈]?注?[＊*※†‡✑①-⑳❶-❿〇零一二三四五六七八九十百千\d]+[\]】）)〕］〉.、]?")
_SPACE = re.compile(r"[\s\u200b\ufeff]+")
_PROMO = re.compile(r"公众号|扫码关注|扫描二维码|关注微信|加微信|微信公众号")


# Only the builder's Chinese controls and fixed captions pass through here.
# Never convert metadata, quoted text, original titles or publication content.
_HANT = str.maketrans("两个书内册单号后处头对导录标点种组译语说读资释阅页顺开关换显继续缩设闭间双编记“”",
                      "兩個書內冊單號後處頭對導錄標點種組譯語說讀資釋閱頁順開關換顯繼續縮設閉間雙編記「」")


def ui_text(language, text):
    lang = language.lower()
    if lang.startswith(("zh-hant", "zh-tw", "zh-hk", "zh-mo")):
        return text.translate(_HANT)
    return text


def reading_language(book):
    if book.language != "zh":
        return book.language
    language = book.meta.get("language") or "zh"
    return {"zh-cn": "zh-Hans", "zh-tw": "zh-Hant"}.get(language.lower(), language)


def tag(node) -> str:
    return etree.QName(node).localname if isinstance(node.tag, str) else ""


def compact(text: str) -> str:
    return _SPACE.sub("", text)


def plain(node) -> str:
    return compact("".join(node.itertext()))


def resolve(document: str, href: str) -> tuple[str, str]:
    """EPUB links are relative to the referring document, even with repeated IDs."""
    url = urlsplit(urljoin(document, href))
    if url.scheme or url.netloc or url.query:
        raise ValueError("Only local EPUB resources are supported by the reading edition")
    return unquote(url.path), unquote(url.fragment)


@dataclass
class Note:
    position: Position
    number: int
    prefix: str = ""
    backlinks: set = field(default_factory=set)
    references: list = field(default_factory=list)
    continuation: list[Position] = field(default_factory=list)
    original_number: str = ""


@dataclass
class Volume:
    language: str
    meta: dict
    documents: dict
    blocks: dict[int, dict[int, etree._Element]]
    coverage: dict
    book: object
    notes: dict[Position, Note] = field(default_factory=dict)
    note_blocks: set[Position] = field(default_factory=set)
    captions: set[Position] = field(default_factory=set)
    markers: dict = field(default_factory=dict)
    replaceable: set = field(default_factory=set)
    campaigns: set[Position] = field(default_factory=set)
    leading: dict = field(default_factory=dict)
    restored_references: list[dict] = field(default_factory=list)

    def node(self, position):
        spine, paragraph = position
        return self.blocks[spine][paragraph]

    def images(self, spine):
        return [n for n in self.documents[spine][1].iter() if tag(n) in ("img", "image")]

    def resource(self, spine, node) -> tuple[str, bytes]:
        href = node.get("src") or node.get("{http://www.w3.org/1999/xlink}href") or node.get("href")
        if not href:
            raise ValueError(f"Missing image source at spine {spine}")
        path, _ = resolve(self.documents[spine][0], href)
        item = self.book.get_item_with_href(path)
        if not item:
            raise ValueError(f"Image not found at spine {spine}")
        return item.media_type, item.get_content()


def read_volume(path: Path, result: AlignmentResult, side: str, *, restore_printed_notes=False) -> Volume:
    book = read_epub(path)
    language = getattr(result, f"{side}_lang")
    inventory = extract_book(book, language=language, include_sentences=result.granularity != "paragraph",
                             granularity="paragraph")
    coverage = inspect_alignment_side(inventory, result, side)
    if coverage["partial_paragraphs"]:
        raise ValueError(f"Partial {side} paragraphs must be repaired before typesetting")
    volume = _original_volume(book, inventory, side, coverage)
    _check_blocks(volume)
    _link_notes(volume, inventory, restore_printed_notes)
    texts = {(sp, i): plain(n) for sp, items in volume.blocks.items() for i, n in items.items()}
    counts = Counter(texts.values())
    volume.campaigns = {pos for pos, text in texts.items() if pos not in volume.note_blocks
                        and counts[text] > 1 and _PROMO.search(text)}
    return volume


def _original_volume(book, inventory, side, coverage, *, warnings=None):
    # Retain the original XML. EbookLib's HTML serialization can flatten ruby and SVG.
    docs = {}
    for spine, item in get_spine_documents(book):
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        try:
            root = etree.fromstring(item.content, parser)
        except etree.XMLSyntaxError:
            if warnings is None:
                raise
            # Only for diagnosis. Keep the original strict XML requirement for publishing.
            from bookalign.epub.cfi import parse_item_xml

            warnings.append({"code": "note_markup_recovered", "at": [spine]})
            root = parse_item_xml(item)
            if root is None:
                raise ValueError("Unreadable note markup")
        docs[spine] = (item.get_name(), root)
    blocks = {spine: {} for spine in docs}
    for record in inventory.paragraph_segments:
        segment = record.segment
        spine, index = segment.chapter_idx, segment.paragraph_idx
        # Use fresh selectors, never XPath expressions from an imported draft.
        nodes = docs[spine][1].xpath(segment.element_xpath)
        if len(nodes) != 1 or index in blocks[spine]:
            if warnings is not None:
                warnings.append({"code": "note_scan_incomplete", "at": [spine, index]})
            raise ValueError(f"Ambiguous {side} paragraph at {(spine, index)}")
        blocks[spine][index] = nodes[0]
    captions = {(sp, p) for sp, rows in blocks.items() for p, node in rows.items() if is_plate_caption(node)}
    return Volume(inventory.language, get_metadata(book), docs, blocks, coverage, book, captions=captions)


def block_images(volume: Volume):
    """Locate standalone plates in document order, independently of paragraph extraction."""
    before, after = defaultdict(list), defaultdict(list)
    for sp, (_, root) in volume.documents.items():
        blocks = {node: (sp, p) for p, node in volume.blocks[sp].items()}
        pending, last = [], None
        for node in root.iter():
            if node in blocks:
                if blocks[node] not in volume.note_blocks:
                    last = blocks[node]
                    if pending:
                        before[last] = pending
                        pending = []
            elif tag(node) in ("img", "image") and not any(n in blocks for n in node.iterancestors()):
                pending.append(node)
        if pending and last is not None:
            after[last] = pending
    return before, after


def _check_blocks(volume: Volume):
    """A missing text node is a build error, including on unaligned pages."""
    for spine, (_, root) in volume.documents.items():
        blocks = set(volume.blocks[spine].values())
        for element in root.xpath("//*[local-name()='body']"):
            for text in element.xpath(".//text()"):
                if not compact(text):
                    continue
                parent = text.getparent()
                if text.is_tail:
                    parent = parent.getparent()
                ancestors = [parent, *parent.iterancestors()]
                if any(tag(n) in ("script", "style") for n in ancestors):
                    continue
                owners = sum(n in blocks for n in ancestors)
                if not owners and text.is_tail and text.getparent() in blocks:
                    # Some editions place the date between a paragraph and its
                    # signature div as a bare text node. Keep its exact location.
                    following = text.getparent().getnext()
                    if following in blocks:
                        volume.leading[following] = str(text)
                        continue
                if owners != 1:
                    raise ValueError(f"Unaccounted or nested text in spine {spine}. Check the extraction.")


def _ruby_key(node):
    """Only a single base with an explicit reading is evidence for a missing callout."""
    if (tag(node) == "ruby" and len(node) == 1 and tag(node[0]) == "rt" and not len(node[0])
            and not compact(node[0].tail or "") and compact(node.text or "") and plain(node[0])):
        return compact(node.text), plain(node[0])
    return None


def _printed_gaps(volume, printed, markers):
    """Locate isolated gaps with a unique exact ruby match, without changing the XML."""
    from bookalign.chapters import _parse_cjk_numeral

    def number(label):
        token = label[1:]
        if len(token) <= 12:
            return int(token) if token.isdecimal() else _parse_cjk_numeral(token)
        return None

    definitions = {pos: label for label, positions in printed.items() if len(positions) == 1
                   for pos in positions}
    events = [(node, (sp, p)) for sp, blocks in volume.blocks.items() for p, block in blocks.items()
              if (sp, p) not in volume.note_blocks for node in block.iterdescendants()
              if node in markers or tag(node) == "ruby"]
    anchors = [(i, markers[node][0], pos[0]) for i, (node, pos) in enumerate(events)
               if node in markers and markers[node][1]]
    referenced = {pos for _, pos, _ in anchors}
    for (a, left, sp), (b, right, end_sp) in zip(anchors, anchors[1:]):
        mid = (left[0], left[1] + 1)
        if (sp != end_sp or right != (left[0], left[1] + 2)
                or mid in referenced or mid not in definitions):
            continue
        labels = [definitions[pos] for pos in (left, mid, right)]
        lo, cur, hi = map(number, labels)
        if (cur is None or lo != cur - 1 or hi != cur + 1 or len({s[0] for s in labels}) != 1):
            continue
        note = volume.node(mid)
        if not len(note) or compact(note.text or "") != labels[1] or not (key := _ruby_key(note[0])):
            continue
        if note[0].tail and not note[0].tail[0].isspace():
            continue
        matches = [(ruby, pos) for ruby, pos in events[a+1:b] if _ruby_key(ruby) == key]
        if len(matches) != 1:
            continue
        ruby, pos = matches[0]
        if any(tag(n) in ("a", "ruby", "rt", "sup") or n in markers for n in ruby.iterancestors()):
            continue
        yield ruby, labels[1], {"note": list(mid), "after_ruby_in": list(pos),
                                "between": [list(left), list(right)]}


def _restore_printed(volume, printed, markers):
    for ruby, label, gap in _printed_gaps(volume, printed, markers):
        # Only the in-memory tree changes. Leave following punctuation after the callout.
        ref = etree.Element("sup")
        ref.text, ref.tail, ruby.tail = label, ruby.tail, None
        ruby.addnext(ref)
        markers[ref] = (tuple(gap["note"]), label, None)
        volume.restored_references.append(gap)
    # The reading order determines the displayed note numbers on every page.
    return {n: markers[n] for blocks in volume.blocks.values() for node in blocks.values()
            for n in node.iterdescendants() if n in markers}


def _note_index(volume: Volume, inventory, problems=None):
    """Share target resolution. Publishing is strict, preflight collects every problem."""
    def problem(code, pos, message):
        if problems is None:
            raise ValueError(f"{message} at {pos}")
        problems.append({"code": code, "at": list(pos)})


    id_map, owners, printed = {}, {}, defaultdict(list)
    pairs = {node: pair for path, root in volume.documents.values()
             for node, pair in reciprocal_notes(root, path).items()}
    ref_ids = {ref: ref.getprevious().get("id") for _, ref in pairs.values()}
    continuation = defaultdict(list)
    for record in inventory.paragraph_segments:
        s = record.segment
        pos = s.chapter_idx, s.paragraph_idx
        node = volume.node(pos)
        owner = note_container(node)
        if s.paratext_kind == "note_body" or owner is not None:
            if owner is None or not owner.get("id"):
                owner = pairs[node][0] if node in pairs else node
            if not owner.get("id"):
                problem("note_no_id", pos, "Unanchored note")
                volume.note_blocks.add(pos)
                continue
            primary = owners.setdefault(owner, pos)
            if primary != pos:
                continuation[primary].append(pos)
            for identifier in {node.get("id"), owner.get("id")} - {None, ""}:
                key = volume.documents[pos[0]][0], identifier
                if id_map.setdefault(key, primary) != primary:
                    problem("note_duplicate_id", pos, "Duplicate note ID")
            volume.note_blocks.add(pos)
        elif match := _MARK.match((node.text or "").strip()):
            printed[match[1]].append(pos)

    markers = {}
    for spine, blocks in volume.blocks.items():
        path = volume.documents[spine][0]
        for index, node in blocks.items():
            if (spine, index) in volume.note_blocks:
                continue
            for n in node.iterdescendants():
                if not isinstance(n.tag, str):
                    continue  # Comments and processing instructions have no attributes.
                if tag(n) == "a":
                    callout = (n.get("role") == "doc-noteref" or "noteref" in n.get(f"{{{EPUB}}}type", "")
                               or "duokan-footnote" in n.get("class", "").split())
                    try:
                        key = resolve(path, n.get("href")) if n.get("href") else None
                    except ValueError:
                        if problems is None:
                            raise
                        key = None  # Never follow external links.
                    if key in id_map:
                        markers[n] = (id_map[key], "", (path, ref_ids.get(n) or n.get("id") or node.get("id")))
                    elif callout:
                        problem("note_broken_link", (spine, index), "Unresolved note link")
                elif ((tag(n) == "sup" or "super" in n.get("class", "").split())
                      and not any(tag(a) == "a" for a in (*n.iterancestors(), *n.iterdescendants()))):
                    label = plain(n)
                    if _MARK.fullmatch(label):
                        if len(printed[label]) != 1:
                            problem("printed_ambiguous", (spine, index), "Missing or ambiguous printed note")
                            continue
                        markers[n] = (printed[label][0], label, None)

    return set(id_map.values()), printed, continuation, markers


def _link_notes(volume: Volume, inventory, restore_printed_notes=False):
    explicit, printed, continuation, markers = _note_index(volume, inventory)
    if restore_printed_notes and printed:
        markers = _restore_printed(volume, printed, markers)
    for marker, (pos, prefix, ref) in markers.items():
        if pos not in volume.notes:
            # Keep local callout numbers for editions whose notes refer to
            # each other by number. IDs remain globally unique in the reader.
            number = re.fullmatch(r"\[(\d{1,6})\]", plain(marker))
            volume.notes[pos] = Note(pos, len(volume.notes) + 1, prefix, continuation=continuation[pos],
                                     original_number=number[1] if number else "")
            volume.note_blocks.add(pos)
        note = volume.notes[pos]
        if prefix and note.references:
            raise ValueError(f"Repeated printed note at {pos}")
        note.references.append(marker)
        volume.markers[marker] = note
        # A noteref may wrap the actual word being annotated. Preserve that
        # content and append the new marker, replacing only labels and icons.
        if prefix or not plain(marker) or _SYMBOL.fullmatch(plain(marker)):
            volume.replaceable.add(marker)
        for part in [pos, *note.continuation]:
            for a in volume.node(part).iterdescendants():
                if tag(a) == "a" and a.get("href") and (
                    a.get("role") == "doc-backlink" or
                    (ref and ref[1] and resolve(volume.documents[pos[0]][0], a.get("href")) == ref)
                ):
                    note.backlinks.add(a)
    if missing := explicit - volume.notes.keys():
        raise ValueError(f"Unreferenced note at {min(missing)}")
    if any(n.prefix for n in volume.notes.values()):
        unmatched = {pos for positions in printed.values() for pos in positions} - volume.notes.keys()
        if unmatched:
            raise ValueError(f"Unmatched printed note at {min(unmatched)}")


@dataclass
class NoteScan:
    """Only coordinates and counts leave the local XML scan."""
    counts: dict | None
    printed: set[Position]
    problems: list[dict]


def extract_with_notes(path: Path, *, language: str, granularity="paragraph", include_sentences=False):
    """Extract once and inspect original note markup before any alignment exists."""
    book = read_epub(path)
    inventory = extract_book(book, language=language, granularity=granularity, include_sentences=include_sentences)
    inventory.source_path = str(path)
    problems = []
    try:
        volume = _original_volume(book, inventory, "input", {}, warnings=problems)
    except (ValueError, etree.LxmlError):
        # Partial indexing could turn a single unreadable file into hundreds of false orphans.
        if not problems or problems[-1]["code"] != "note_scan_incomplete":
            problems.append({"code": "note_scan_incomplete"})
        return inventory, NoteScan(None, set(), problems)
    explicit, printed, _, markers = _note_index(volume, inventory, problems)
    linked = Counter(pos for pos, _, _ in markers.values())
    printed_refs = sum(bool(label) for _, label, _ in markers.values())
    for pos in sorted(explicit - linked.keys()):
        problems.append({"code": "note_orphan", "at": list(pos)})
    # An isolated star at the beginning of a line may be ordinary prose.
    positions = set()
    if printed_refs or sum(bool(group) for group in printed.values()) >= 3:
        positions = {pos for group in printed.values() for pos in group}
    if positions:
        gaps = {tuple(gap["note"]): gap for _, _, gap in _printed_gaps(volume, printed, markers)}
        for pos in sorted(positions):
            if pos in gaps:
                problems.append({"code": "printed_gap", "at": list(pos), **gaps[pos]})
            elif not linked[pos]:
                problems.append({"code": "printed_orphan", "at": list(pos)})
            elif linked[pos] > 1:
                problems.append({"code": "printed_repeated", "at": list(pos)})
    counts = {"explicit": len(explicit), "explicit_links": len(markers) - printed_refs,
              "printed": len(positions), "printed_links": printed_refs}
    return inventory, NoteScan(counts, positions, problems)
