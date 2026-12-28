"""Recover print structure and note relationships from the two original EPUBs."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
import re
from urllib.parse import unquote, urljoin, urlsplit

from lxml import etree

from bookalign.api import extract_book
from bookalign.epub.extractor import note_container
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
_HANT = str.maketrans("两个书内册单号后处头对导录标点种组译语说读资释阅页顺开关换显继续缩设闭间双“”",
                      "兩個書內冊單號後處頭對導錄標點種組譯語說讀資釋閱頁順開關換顯繼續縮設閉間雙「」")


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
    # Retain the original XML. EbookLib's HTML serialization can flatten ruby and SVG.
    docs = {}
    for spine, item in get_spine_documents(book):
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        root = etree.fromstring(item.content, parser)
        docs[spine] = (item.get_name(), root)
    blocks = {spine: {} for spine in docs}
    for record in inventory.paragraph_segments:
        segment = record.segment
        spine, index = segment.chapter_idx, segment.paragraph_idx
        # Use fresh selectors, never XPath expressions from an imported draft.
        nodes = docs[spine][1].xpath(segment.element_xpath)
        if len(nodes) != 1 or index in blocks[spine]:
            raise ValueError(f"Ambiguous {side} paragraph at {(spine, index)}")
        blocks[spine][index] = nodes[0]
    volume = Volume(language, get_metadata(book), docs, blocks, coverage, book)
    _check_blocks(volume)
    _link_notes(volume, inventory, restore_printed_notes)
    texts = {(sp, i): plain(n) for sp, items in blocks.items() for i, n in items.items()}
    counts = Counter(texts.values())
    volume.campaigns = {pos for pos, text in texts.items() if pos not in volume.note_blocks
                        and counts[text] > 1 and _PROMO.search(text)}
    return volume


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


def _restore_printed(volume, printed, markers):
    """Fill isolated gaps in a printed series only after a unique exact ruby match."""
    from bookalign.chapters import _parse_cjk_numeral

    def number(label):
        token = label[1:]
        return int(token) if token.isdecimal() else _parse_cjk_numeral(token)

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
        # Only the in-memory tree changes. Leave following punctuation after the callout.
        ref = etree.Element("sup")
        ref.text, ref.tail, ruby.tail = labels[1], ruby.tail, None
        ruby.addnext(ref)
        markers[ref] = (mid, labels[1], None)
        volume.restored_references.append({"note": list(mid), "after_ruby_in": list(pos),
                                           "between": [list(left), list(right)]})
    # The reading order determines the displayed note numbers on every page.
    return {n: markers[n] for blocks in volume.blocks.values() for node in blocks.values()
            for n in node.iterdescendants() if n in markers}


def _link_notes(volume: Volume, inventory, restore_printed_notes=False):
    """Resolve explicit targets first. Require an exact bijection for printed star notes."""
    id_map, owners, printed = {}, {}, defaultdict(list)
    continuation = defaultdict(list)
    for record in inventory.paragraph_segments:
        s = record.segment
        pos = s.chapter_idx, s.paragraph_idx
        node = volume.node(pos)
        owner = note_container(node)
        if s.paratext_kind == "note_body" or owner is not None:
            if owner is None or not owner.get("id"):
                owner = node
            if not owner.get("id"):
                raise ValueError(f"Unanchored note at {pos}")
            primary = owners.setdefault(owner, pos)
            if primary != pos:
                continuation[primary].append(pos)
            for identifier in {node.get("id"), owner.get("id")} - {None, ""}:
                key = volume.documents[pos[0]][0], identifier
                if id_map.setdefault(key, primary) != primary:
                    raise ValueError(f"Duplicate note ID at {pos}")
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
                if tag(n) == "a" and n.get("href"):
                    key = resolve(path, n.get("href"))
                    if key in id_map:
                        markers[n] = (id_map[key], "", (path, n.get("id") or node.get("id")))
                    elif (n.get("role") == "doc-noteref" or "noteref" in n.get(f"{{{EPUB}}}type", "")
                          or "duokan-footnote" in n.get("class", "").split()):
                        raise ValueError(f"Unresolved note link at {(spine, index)}")
                elif ((tag(n) == "sup" or "super" in n.get("class", "").split())
                      and not any(tag(a) == "a" for a in (*n.iterancestors(), *n.iterdescendants()))):
                    label = plain(n)
                    if _MARK.fullmatch(label):
                        if len(printed[label]) != 1:
                            raise ValueError(f"Missing or ambiguous printed note at {(spine, index)}")
                        markers[n] = (printed[label][0], label, None)

    if restore_printed_notes and printed:
        markers = _restore_printed(volume, printed, markers)
    for marker, (pos, prefix, ref) in markers.items():
        if pos not in volume.notes:
            volume.notes[pos] = Note(pos, len(volume.notes) + 1, prefix, continuation=continuation[pos])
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
    if missing := set(id_map.values()) - volume.notes.keys():
        raise ValueError(f"Unreferenced note at {min(missing)}")
    if any(n.prefix for n in volume.notes.values()):
        unmatched = {pos for positions in printed.values() for pos in positions} - volume.notes.keys()
        if unmatched:
            raise ValueError(f"Unmatched printed note at {min(unmatched)}")
