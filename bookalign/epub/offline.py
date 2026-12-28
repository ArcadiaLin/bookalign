"""Optional self-contained HTML rendition of the sanitized reading edition."""

from __future__ import annotations

from base64 import b64encode
from copy import deepcopy
from hashlib import sha256
from html import escape
from pathlib import Path

from lxml import etree

from bookalign.epub.package import LANG, Package, add
from bookalign.epub.structure import EPUB, ui_text


def _fragment(package: Package, name: str):
    page = package.pages[name]
    root = deepcopy(page.body)
    root.tag = "section"
    root.set("id", name.removesuffix(".xhtml"))
    root.set("data-title", page.title)
    root.set("lang", page.language)
    for element in root.iter():
        element.attrib.pop(f"{{{EPUB}}}type", None)
        element.attrib.pop(LANG, None)
        if element.tag == "a":
            file, _, fragment = element.get("href").partition("#")
            element.set("href", "#" + (fragment or file.removesuffix(".xhtml")))
        if element.tag == "img":
            media, body = package.assets[element.get("src")]
            element.set("src", f"data:{media};base64,{b64encode(body).decode('ascii')}")
    etree.cleanup_namespaces(root)
    return root


def render_html(package: Package, metadata: dict, language: str) -> str:
    """Use only builder-generated pages. Never evaluate supplied EPUB scripts or HTML."""
    main, library = etree.Element("main"), etree.Element("div", id="library")
    landing = add(main, "div", cls="landing", id="start")
    for name, page in package.pages.items():
        fragment = _fragment(package, name)
        if name == "cover.xhtml":
            landing.append(fragment)
        elif name == "title.xhtml":
            landing.append(fragment)
            entry = fragment.find(".//a")
            entry.set("href", "#ch01")
            entry.text = ui_text(language, "开始阅读　→")
            add(entry.getparent(), "a", ui_text(language, "版本说明"), href="#edition", cls="imprint")
        elif page.linear and name != "nav.xhtml":
            main.append(fragment)
        else:
            library.append(fragment)
    bar = Path(__file__).with_name("reader_template.html").read_text(encoding="utf-8")
    bar = ui_text(language, bar)
    typography = package.assets["reading.css"][1].decode("utf-8")
    body = "".join(etree.tostring(node, method="html", encoding="unicode") for node in (main, library))
    # Insert publication data last. A book string cannot become a template directive.
    title = escape(metadata["title"])
    identity = sha256(body.encode()).hexdigest()[:20]
    template = bar.replace("__LANG__", escape(language)).replace("__ID__", identity).replace("__CSS__", typography)
    left, right = template.split("__BOOK__")
    return left.replace("__TITLE__", title) + body + right
