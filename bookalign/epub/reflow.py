"""Make a local reading-order copy for flat, arbitrarily chunked XHTML."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from bookalign.epub.package import Package, XHTML, add
from bookalign.epub.structure import _check_blocks, _original_volume, block_images, tag

# Only the side needing reflow is restricted. Complex books already organized by
# chapter keep all their original resources, links and formatting, byte for byte.
_TEXT = {"p", "span", "div", "strong", "em", "i", "b", "s", "sup", "sub", "u", "small", "q",
         "rt", "rp", "ruby", "br", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "img"}


def _copy(volume, package, sp, node):
    block = deepcopy(node)
    block.tail = None
    if tag(block) == "span":
        block.tag = f"{{{XHTML}}}p"  # Loose line at a document seam.
    for element in block.iter():
        name = tag(element)
        if not name:
            continue
        if name not in _TEXT or element.get("href") is not None:
            raise ValueError(f"Cannot safely reflow {name} markup at spine {sp}")
        if name == "img":
            _, data = volume.resource(sp, element)
            element.set("src", package.image(data))
        for key in list(element.attrib):
            if key not in {"class", "lang", "dir", "alt", "title", "src", "{http://www.w3.org/XML/1998/namespace}lang"}:
                del element.attrib[key]
    return block


def reflow(book, view, sections, output: Path, identity):
    """Use only fresh inventory selectors. Never execute selectors from a saved plan."""
    volume = _original_volume(book, view, "reflow", {})
    _check_blocks(volume)
    if volume.leading or any(r.segment.paratext_kind == "note_body" for r in view.paragraph_segments):
        raise ValueError("Reflow cannot move notes or unowned text between files")
    for sp, (_, root) in volume.documents.items():
        if not volume.blocks[sp] and volume.images(sp):
            raise ValueError(f"Cannot reflow an image-only document at spine {sp}")
        for n in root.iter():
            if (tag(n) in {"video", "audio", "object", "svg", "math", "canvas", "iframe", "image"}
                    or tag(n) == "a" and n.get("href")):
                raise ValueError(f"Cannot safely reflow {tag(n)} markup at spine {sp}")
    before, after = block_images(volume)
    package = Package()
    nav = package.page("nav.xhtml", "Contents", view.language, "frontmatter")
    toc = add(nav, "nav", kind="toc")
    add(toc, "h1", "Contents")
    listing = add(toc, "ol")
    for i, section in enumerate(sections, 1):
        name = f"section-{i:04d}.xhtml"
        title = (f"{section.volume} · {section.number}" if section.number else f"§ {i}")
        add(add(listing, "li"), "a", title, href=name)
        body = package.page(name, title, view.language, "chapter" if section.number else "division")
        for record in view.paragraph_segments[section.start:section.stop]:
            s = record.segment
            sp = s.chapter_idx
            key = sp, s.paragraph_idx
            for image in before.get(key, ()):
                parent = add(body, "p") if key in volume.captions else body
                parent.append(_copy(volume, package, sp, image))
            body.append(_copy(volume, package, sp, volume.node(key)))
            for image in after.get(key, ()):
                body.append(_copy(volume, package, sp, image))
    metadata = {"title": volume.meta.get("title") or "BookAlign", "subtitle": "",
                "author": volume.meta.get("author") or ""}
    package.write(output, metadata, [view.language], identity)
