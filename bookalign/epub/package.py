"""Small EPUB 3 container for a reflowable reading edition, including legacy NCX."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from lxml import etree as ET

from bookalign.epub.structure import EPUB

XHTML = "http://www.w3.org/1999/xhtml"
LANG = "{http://www.w3.org/XML/1998/namespace}lang"
OPF = "http://www.idpf.org/2007/opf"
NCX = "http://www.daisy.org/z3986/2005/ncx/"
DC = "{http://purl.org/dc/elements/1.1/}"
CONTAINER = b'''<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="EPUB/package.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>'''


def xml(node):
    return ET.tostring(node, encoding="utf-8", xml_declaration=True)


def add(parent, name, text=None, *, cls="", kind="", lang="", **attrs):
    if cls:
        attrs["class"] = cls
    if kind:
        attrs[f"{{{EPUB}}}type"] = kind
    if lang:
        attrs["lang"] = attrs[LANG] = lang
    child = ET.SubElement(parent, name, attrs)
    child.text = text
    return child


@dataclass
class Page:
    title: str
    language: str
    role: str
    linear: bool = True

    def __post_init__(self):
        self.root = ET.Element("html", {LANG: self.language, "lang": self.language},
                               nsmap={None: XHTML, "epub": EPUB})
        head = add(self.root, "head")
        add(head, "title", self.title)
        add(head, "link", rel="stylesheet", href="reading.css", type="text/css")
        self.body = add(self.root, "body", kind=self.role)


def _ncx(uid, title, pages):
    root = ET.Element("ncx", version="2005-1", nsmap={None: NCX})
    head = add(root, "head")
    for key, value in [("uid", uid), ("depth", "1"), ("totalPageCount", "0"), ("maxPageNumber", "0")]:
        ET.SubElement(head, "meta", name=f"dtb:{key}", content=value)
    add(add(root, "docTitle"), "text", title)
    nav = add(root, "navMap")
    for i, (name, page) in enumerate(pages.items(), 1):
        point = add(nav, "navPoint", id=f"p{i}", playOrder=str(i))
        add(add(point, "navLabel"), "text", page.title)
        add(point, "content", src=name)
    return xml(root)


class Package:
    def __init__(self):
        self.pages: dict[str, Page] = {}
        self.assets: dict[str, tuple[str, bytes]] = {}
        self.cover = ""

    def page(self, filename, *args, **kwargs):
        if filename in self.pages:
            raise ValueError(f"Repeated page {filename}")
        entry = Page(*args, **kwargs)
        self.pages[filename] = entry
        return entry.body

    def image(self, data, *, cover=False):
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            ext, media = "png", "image/png"
        elif data.startswith(b"\xff\xd8\xff"):
            ext, media = "jpg", "image/jpeg"
        else:
            raise ValueError("The reading edition supports JPEG and PNG images")
        name = f"images/{sha256(data).hexdigest()[:20]}.{ext}"
        self.assets[name] = media, data
        if cover:
            self.cover = name
        return name

    def write(self, output, metadata, languages, identity):
        uid = f"urn:uuid:{uuid5(NAMESPACE_URL, 'urn:bookalign:' + identity)}"
        root = ET.Element("package", {"version": "3.0", "unique-identifier": "identifier"},
                          nsmap={None: OPF, "dc": DC[1:-1]})
        meta = add(root, "metadata")
        add(meta, DC+"identifier", uid, id="identifier")
        title = " · ".join(filter(None, (metadata["title"], metadata["subtitle"])))
        add(meta, DC+"title", title)
        for language in dict.fromkeys(languages):
            add(meta, DC+"language", language)
        for key, role in (("author", "aut"), ("translator", "trl"), ("annotator", "ann")):
            if metadata.get(key):
                add(meta, DC+("creator" if role == "aut" else "contributor"), metadata[key], id=key)
                add(meta, "meta", role, refines=f"#{key}", property="role", scheme="marc:relators")
        add(meta, "meta", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), property="dcterms:modified")
        if self.cover:
            ET.SubElement(meta, "meta", name="cover", content="jacket")
        manifest = add(root, "manifest")
        spine = add(root, "spine", toc="ncx")
        # Normalize CRLF in Windows skill archives just like the HTML template.
        css = Path(__file__).with_name("reading.css").read_text(encoding="utf-8")
        self.assets["reading.css"] = ("text/css", css.encode("utf-8"))
        self.assets["toc.ncx"] = ("application/x-dtbncx+xml", _ncx(uid, title, self.pages))
        for i, (name, (media, _)) in enumerate(self.assets.items()):
            key = "ncx" if name == "toc.ncx" else f"asset{i}"
            if name == self.cover:
                key = "jacket"
            item = add(manifest, "item", id=key, href=name, **{"media-type": media})
            if name == self.cover:
                item.set("properties", "cover-image")
        for i, (name, page) in enumerate(self.pages.items()):
            key = f"page{i}"
            item = add(manifest, "item", id=key, href=name, **{"media-type": "application/xhtml+xml"})
            if name == "nav.xhtml":
                item.set("properties", "nav")
            add(spine, "itemref", idref=key, linear="yes" if page.linear else "no")
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("mimetype", "application/epub+zip", compress_type=ZIP_STORED)
            archive.writestr("META-INF/container.xml", CONTAINER)
            archive.writestr("EPUB/package.opf", xml(root))
            for name, (_, data) in self.assets.items():
                archive.writestr("EPUB/" + name, data)
            for name, page in self.pages.items():
                archive.writestr("EPUB/" + name, xml(page.root))
