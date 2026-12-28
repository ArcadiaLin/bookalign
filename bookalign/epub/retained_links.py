"""Resolve local links after translated blocks have moved into a shared appendix."""

from __future__ import annotations

from collections import Counter
import posixpath
from urllib.parse import quote, unquote, urlsplit

from ebooklib import epub
from lxml import etree

from bookalign.epub.reader import get_spine_documents


_FORMATS = {
    "image/jpeg": ("jpg", b"\xff\xd8\xff"),
    "image/png": ("png", b"\x89PNG\r\n\x1a\n"),
    "image/gif": ("gif", b"GIF8"),
}


def _local(base: str, href: str) -> tuple[str, str] | None:
    """Resolve only a name in the EPUB package. Never read a URL or a file path."""
    try:
        url = urlsplit(href.strip())
    except ValueError:
        return None
    if url.scheme or url.netloc or url.query:
        return None
    path = posixpath.join(posixpath.dirname(base), unquote(url.path)) if url.path else base
    return posixpath.normpath(path).lstrip("/"), unquote(url.fragment)


def _image_targets(doc: epub.EpubHtml) -> dict[str, tuple[str, str]]:
    data = doc.get_content()
    if not data:
        return {}
    root = etree.fromstring(data, parser=etree.XMLParser(
        recover=True, resolve_entities=False, no_network=True,
    ))
    if root is None:
        return {}
    counts = Counter(root.xpath("//@id"))
    return {
        img.get("id"): (img.get("src"), img.get("alt", ""))
        for img in root.xpath('//*[local-name()="img" and @src and @id]')
        if counts[img.get("id")] == 1
    }


def _copy_image(book, item, doc_name, used):
    if item is None or item.media_type not in _FORMATS:
        return None
    ext, signature = _FORMATS[item.media_type]
    data = item.get_content()
    if not data or not data.startswith(signature):
        return None

    number = 1
    while True:
        uid = f"bookalign-linked-image-{number}"
        dest = f"images/{uid}.{ext}"
        if uid not in used and book.get_item_with_id(uid) is None and book.get_item_with_href(dest) is None:
            break
        number += 1
    book.add_item(epub.EpubImage(uid=uid, file_name=dest, media_type=item.media_type, content=data))
    return uid, posixpath.relpath(dest, posixpath.dirname(doc_name))


def _append_image(book, item, alt, main, doc_name, used):
    asset = _copy_image(book, item, doc_name, used)
    if asset is None:
        return None
    uid, src = asset
    ns = etree.QName(main.tag).namespace
    block = etree.SubElement(main, f"{{{ns}}}p")
    etree.SubElement(block, f"{{{ns}}}img", id=uid, alt=alt, style="max-width:100%;height:auto", src=src)
    used.add(uid)
    return uid


def resolve_retained_links(
    origins, main, doc_name: str, source_book: epub.EpubBook, target_book: epub.EpubBook, renamed: dict[str, str],
) -> None:
    """Connect forward references to rendered IDs, or an explicitly linked raster image.

    Keep scope by the original target document. Leave unknown links intact for
    the audit instead of redirecting by filename or guessing a chapter.
    """
    docs = dict(get_spine_documents(target_book))
    by_name = {doc.get_name(): doc for doc in docs.values()}
    anchors = Counter()
    links = []
    used = set(main.xpath(".//@id"))
    inline = {}
    for index, block in origins:
        if index not in docs:
            continue
        name = docs[index].get_name()
        anchors.update((name, value) for value in block.xpath("descendant-or-self::*/@id"))
        for image in block.xpath('descendant-or-self::*[local-name()="img" and @src]'):
            asset = _local(name, image.get("src"))
            if not asset or asset[1]:
                continue
            path = asset[0]
            if path not in inline:
                inline[path] = _copy_image(source_book, target_book.get_item_with_href(path), doc_name, used)
            if inline[path]:
                image.set("src", inline[path][1])
        for node in block.xpath('descendant-or-self::*[local-name()="a" and @href]'):
            dest = _local(name, node.get("href"))
            if dest and dest[1] and dest[0] in by_name:
                links.append((node, *dest))

    images = {}
    copied = {}
    for node, path, fragment in links:
        actual = renamed.get(fragment, fragment)
        if anchors[path, actual] == 1:
            node.set("href", "#" + quote(actual))
            continue
        if fragment in used:  # An already resolved intra-appendix link.
            continue
        if path not in images:
            images[path] = _image_targets(by_name[path])
        if fragment not in images[path]:
            continue
        src, alt = images[path][fragment]
        asset = _local(path, src)
        if not asset or asset[1]:
            continue
        name = asset[0]
        if name not in copied:
            copied[name] = _append_image(source_book, target_book.get_item_with_href(name), alt, main, doc_name, used)
        if copied[name]:
            node.set("href", "#" + copied[name])
