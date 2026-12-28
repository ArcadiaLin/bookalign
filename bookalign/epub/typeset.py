"""Typeset original blocks once, without importing active markup or sentence fragments."""

from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256

from bookalign.editorial import SIDES, PAUSE, reading_chapters, row_layout
from bookalign.epub.package import Package, add
from bookalign.epub.structure import block_images, plain, reading_language, resolve, tag, ui_text

_INLINE = {"ruby", "rt", "rp", "br", "em", "strong", "sub", "sup", "i", "b", "u", "s", "q", "small"}
_STYLES = {"em-sesame": "stress", "gfont": "date", "sub": "subscript", "tcy": "digits", "kai": "cursive"}


def _clean(text):
    return (text or "").replace("\u200b", "").replace("\ufeff", "")


def _append(parent, text):
    if len(parent):
        parent[-1].tail = (parent[-1].tail or "") + text
    else:
        parent.text = (parent.text or "") + text


def _reading(node, skip):
    """Compare the entire text including ruby, excluding generated link labels."""
    yield node.text or ""
    for child in node:
        if child not in skip and tag(child):
            yield from _reading(child, skip)
        yield child.tail or ""


def _as_text(node, skip):
    return _clean("".join(_reading(node, skip))).strip()


def _note_id(side, note):
    return f"n-{SIDES[side][0]}{note.number}"


def _block_id(side, sp, p):
    return f"b-{SIDES[side][0]}{sp}-{p}"


def _page_links(books, plan):
    """Translate original links to page-start headings into generated page names."""
    mapped = {}

    def register(side, sp, filename):
        book = books[side]
        first = book.blocks[sp].get(0)
        if first is None or tag(first) not in ("h1", "h2") or not first.get("id"):
            return
        path, root = book.documents[sp]
        key = first.get("id")
        if sum(element.get("id") == key for element in root.iter()) == 1:
            mapped[side, path, key] = filename

    for number, parts in enumerate(reading_chapters(plan), 1):
        for part in parts:
            for side, key in enumerate(SIDES):
                if any(0 in row[side] for row in part["rows"]):
                    register(side, part[key], f"ch{number:02}.xhtml")
    for number, spec in enumerate(plan["pages"], 1):
        register(SIDES.index(spec["side"]), spec["spine"], f"extra{number:02}.xhtml")
    return mapped


def _styles(node):
    classes = node.get("class", "").split()
    if {"btm", "wb6", "vbooks_author"}.intersection(classes):
        return "signature"
    if PAUSE.fullmatch(plain(node)):
        return "pause"
    out = []
    prev = node.getprevious()
    if prev is not None and tag(prev) == "p" and not plain(prev):
        out.append("spaced")
    if plain(node).startswith(("「", "『", "“", "‘", "──", "——")):
        out.append("dialogue")
    if "mt1" in node.getparent().get("class", "").split() and prev is None:
        out.append("year")
    return " ".join(out)


class Typesetter:
    def __init__(self, edition, plan):
        self.books = edition.books
        self.plan = plan
        self.package = Package()
        self.languages = tuple(reading_language(b) for b in self.books)
        self.seen = {}
        self.counts = Counter(groups=0, one_sided_groups=0, notes=0, scene_breaks=0, archived=0)
        self.links = defaultdict(list)
        self.locations = {}
        self.archive = {tuple(item) for item in plan["archive"]}
        self.images = set()
        self.plates = [block_images(book) for book in self.books]
        self.page_links = _page_links(self.books, plan)
        self.converted = Counter()

    def ui(self, text):
        return ui_text(self.languages[1], text)

    def _label(self, side, note):
        return f"{'原' if side == 0 else self.ui('译')}{note.original_number or note.number}"

    def record(self, side, sp, p, kind):
        key = _block_id(side, sp, p)
        if key in self.seen:
            raise ValueError(f"Duplicate typeset block {key}")
        self.seen[key] = kind
        self.counts[kind] += 1
        return key

    def picture(self, parent, side, sp, node, *, inline):
        self.images.add(node)
        _, data = self.books[side].resource(sp, node)
        src = self.package.image(data)
        alt = node.get("alt") or self.ui("原书用字" if inline else "原版书影")
        add(parent, "img", src=src, alt=alt, cls="glyph" if inline else "plate")
        self.counts["inline_images" if inline else "plates"] += 1

    def _reference(self, parent, side, note, chapter):
        key = _note_id(side, note)
        if not chapter:
            raise ValueError("Provide a page for the note reference")
        location = self.locations.setdefault(key, (chapter, side, note))
        refid = f"r-{key}-{len(self.links[key]) + 1}"
        # Local notes on an unpaired preface travel with that page. A cross-page
        # reference needs a dedicated placement, not a backlink emitted too early.
        if isinstance(chapter, str) or isinstance(location[0], str):
            if chapter != location[0]:
                raise ValueError("Check a shared note crossing a supplementary page")
            origin = destination = chapter
        else:
            origin, destination = f"ch{chapter:02}.xhtml", f"notes{location[0]:02}.xhtml"
        self.links[key].append(f"{origin}#{refid}")
        self.counts["references"] += 1
        return add(parent, "a", self._label(side, note), cls="marker", id=refid, kind="noteref",
                   href=f"{destination}#{key}", role="doc-noteref")

    def _copy(self, source, parent, side, sp, chapter, skip, generated):
        book = self.books[side]
        for n in source:
            name = tag(n)
            if n in skip or not name:
                pass
            elif n in book.markers:
                if n not in book.replaceable:
                    child = add(parent, "span", _clean(n.text) or None)
                    self._copy(n, child, side, sp, chapter, skip, generated)
                generated.add(self._reference(parent, side, book.markers[n], chapter))
                self.images.update(c for c in n.iterdescendants() if tag(c) == "img")
            elif name in ("img", "image"):
                self.picture(parent, side, sp, n, inline=True)
            elif name == "a" and n.get("href") and isinstance(chapter, str):
                try:
                    destination = self.page_links.get((side, *resolve(book.documents[sp][0], n.get("href"))))
                except ValueError:
                    destination = None
                child = add(parent, "a" if destination else "span", _clean(n.text) or None)
                if destination:
                    child.set("href", destination)
                    self.counts["heading_links"] += 1
                else:
                    self.converted[name] += 1
                self._copy(n, child, side, sp, chapter, skip, generated)
            else:
                if name in ("script", "style", "iframe", "object", "audio", "video", "svg", "math", "form"):
                    raise ValueError(f"Unsupported {name} inside a reading block at spine {sp}")
                if name not in _INLINE and name != "span":
                    self.converted[name] += 1
                if name == "ruby":
                    self.counts["ruby"] += 1
                cls = " ".join(_STYLES[c] for c in n.get("class", "").split() if c in _STYLES)
                child = add(parent, name if name in _INLINE else "span", _clean(n.text) or None, cls=cls)
                self._copy(n, child, side, sp, chapter, skip, generated)
            _append(parent, _clean(n.tail))

    def block(self, parent, side, sp, p, kind, *, chapter=None, heading=False, note=None, inline=False):
        book = self.books[side]
        orig = book.blocks[sp][p]
        caption = (sp, p) in book.captions
        before, after = self.plates[side]
        if inline and (caption or (sp, p) in before or (sp, p) in after):
            raise ValueError("Cannot join paragraphs across an illustration")
        if caption:
            parent = add(parent, "figure", cls="illustration")
            kind = "captions"
        key = self.record(side, sp, p, kind)
        for image in before.get((sp, p), ()):
            self.picture(parent, side, sp, image, inline=False)
        element = "figcaption" if caption else "h1" if heading else "span" if inline else "p"
        target = add(parent, element, cls="" if heading or inline else _styles(orig),
                     id=key, lang=self.languages[side])
        skip = note.backlinks if note else set()
        prefix = note.prefix if note else ""
        leading = _clean(book.leading.get(orig))
        if leading:
            self.counts["restored_text_nodes"] += 1
        text = _clean(orig.text).lstrip().removeprefix(prefix)
        # A final space in the first text node can separate words before a ruby
        # or other inline element. Only trim at the edges of the entire block.
        target.text = (leading + text) or None
        generated = set()
        self._copy(orig, target, side, sp, chapter, skip, generated)
        if target.text:
            target.text = target.text.lstrip() if len(target) else target.text.strip()
        expected = (leading + _as_text(orig, skip | book.replaceable).removeprefix(prefix)).strip()
        if _as_text(target, generated) != expected:
            raise ValueError(f"Changed characters in {key}")
        for image in after.get((sp, p), ()):
            self.picture(parent, side, sp, image, inline=False)
        return target

    def footnotes(self, chapter, body):
        for key, (number, side, note) in self.locations.items():
            if number != chapter:
                continue
            aside = add(body, "aside", cls=SIDES[side], id=key, kind="footnote", role="doc-footnote")
            links = add(aside, "div", cls="note-label")
            for i, href in enumerate(self.links[key], 1):
                text = f"{self._label(side, note)}　↩" if i == 1 else f"　↩ {i}"
                add(links, "a", text, href=href, role="doc-backlink", **{"aria-label": f"返回正文 {self._label(side, note)}"})
            self.block(aside, side, *note.position, "notes", note=note)
            for pos in note.continuation:
                self.block(aside, side, *pos, "continued_note_blocks", note=note)

    def parallel(self, body, chapter, number, offset=0):
        layout = row_layout(chapter)
        for index, row in enumerate(chapter["rows"], 1 + offset):
            if row in chapter["headings"] or row in chapter["breaks"]:
                for side, ids in enumerate(row):
                    self.record(side, chapter[SIDES[side]], ids[0], "merged_marks")
                if row in chapter["breaks"]:
                    self.counts["scene_breaks"] += 1
                    add(body, "div", "◆", cls="scene", role="separator")
                continue
            active = [[p for p in ids if (key, chapter[key], p) not in self.archive]
                      for key, ids in zip(SIDES, row)]
            kind, note, join = layout.get(tuple(map(tuple, row)), ("", "", {}))
            if note:
                add(body, "p", self.ui("编校记　") + note, cls="editorial-note", lang=self.languages[1],
                    id=f"e-{number}-{index}")
                self.counts["editorial_notes"] += 1
            if not any(active):
                continue
            if all((chapter[SIDES[side]], p) in self.books[side].captions
                   for side, ids in enumerate(active) for p in ids):
                # A translated caption is part of a plate, not a gap in the original.
                for side, ids in enumerate(active):
                    for p in ids:
                        self.block(body, side, chapter[SIDES[side]], p, "captions", chapter=number)
                continue
            if not all(active):
                self.counts["one_sided_groups"] += 1
            self.counts["groups"] += 1
            inset = any(tag(a) == "blockquote" for side, ids in enumerate(active) for p in ids
                        for a in self.books[side].blocks[chapter[SIDES[side]]][p].iterancestors())
            subheading = any(tag(self.books[side].blocks[chapter[SIDES[side]]][p]) in ("h3", "h4", "h5", "h6")
                             for side, ids in enumerate(active) for p in ids)
            style = "parallel" + (" inset" if inset else "") + (" subheading" if subheading else "")
            if kind:
                style += " " + kind
                self.counts[kind + "_groups"] += 1
            group = add(body, "div", id=f"g-{number}-{index}", cls=style)
            for side, ids in enumerate(active):
                if ids:
                    key = SIDES[side]
                    part = add(group, "div", cls=key, lang=self.languages[side])
                    sp = chapter[key]
                    joined = set(join.get(key, ()))
                    for j, p in enumerate(ids):
                        inline = p in joined or (j + 1 < len(ids) and ids[j + 1] in joined)
                        if p in joined:
                            if not self.languages[side].startswith(("zh", "ja")):
                                _append(line, " ")
                            self.counts["joined_paragraphs"] += 1
                        elif inline:
                            line = add(part, "p", cls=_styles(self.books[side].blocks[sp][p]))
                        self.block(line if inline else part, side, sp, p, f"{key}_paragraphs",
                                   chapter=number, inline=inline)

    def finish(self):
        archived = []
        for key, sp, p in sorted(self.archive):
            side = SIDES.index(key)
            block = self.books[side].blocks[sp][p]
            archived.append({"id": self.record(side, sp, p, "archived"),
                             "sha256": sha256(plain(block).encode()).hexdigest()})
        for side, book in enumerate(self.books):
            for sp, blocks in book.blocks.items():
                for p in blocks:
                    if _block_id(side, sp, p) not in self.seen:
                        raise ValueError(f"Untypeset {SIDES[side]} block at {(sp, p)}")
                if any(n not in self.images for n in book.images(sp)):
                    raise ValueError(f"Unplaced image at {SIDES[side]} spine {sp}")
            for note in book.notes.values():
                if len(note.references) != len(self.links[_note_id(side, note)]):
                    raise ValueError(f"Note reference count changed at {note.position}")
        return {"counts": dict(self.counts), "archived": archived, "blocks_accounted": len(self.seen),
                "flattened_inline_tags": dict(self.converted)}
