"""Reflowable EPUB with chapter-local notes and preserved supplementary material."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from bookalign.edition_review import apply_confirmed
from bookalign.editorial import SIDES, Edition, reading_chapters
from bookalign.epub.audit import audit_epub
from bookalign.epub.package import add
from bookalign.epub.structure import plain
from bookalign.epub.typeset import Typesetter


def _masthead(parent, caption, title):
    header = add(parent, "header")
    add(header, "p", caption, cls="eyebrow")
    add(header, "h1", title)
    return header


def _footer(parent, links):
    block = add(parent, "footer")
    for title, href in links:
        add(block, "a", title, href=href)


def _front(ts, cover):
    pkg, meta = ts.package, ts.plan["metadata"]
    ja, zh = ts.languages
    if cover:
        body = pkg.page("cover.xhtml", "封面", zh, "cover")
        body.set("class", "cover")
        add(body, "img", src=pkg.image(cover.read_bytes(), cover=True), alt=meta["title"])
    body = pkg.page("title.xhtml", ts.ui("扉页"), zh, "titlepage")
    panel = add(body, "div", cls="titlepage")
    add(panel, "p", meta["subtitle"], cls="eyebrow")
    add(panel, "h1", meta["title"], lang=ja)
    if meta["translated_title"] and meta["translated_title"] != meta["title"]:
        add(panel, "p", meta["translated_title"], cls="translated-title", lang=zh)
    credits = add(panel, "div", cls="credits")
    for key, label, lang in [("author", "著", ja), ("translator", "译", zh), ("annotator", "原书注解", ja)]:
        if meta.get(key):
            row = add(credits, "p")
            add(row, "span", meta[key], lang=lang)
            add(row, "small", ts.ui(label))
    add(panel, "a", ts.ui("目　录"), cls="entry", href="nav.xhtml")
    body = pkg.page("nav.xhtml", ts.ui("目录"), zh, "frontmatter")
    add(body, "p", meta["subtitle"], cls="eyebrow nav-label")
    nav = add(body, "nav", kind="toc", id="toc")
    add(nav, "h1", ts.ui("目录"))
    items = add(nav, "ol", cls="contents")
    marks = add(body, "nav", kind="landmarks", hidden="hidden")
    add(marks, "h2", ts.ui("导航"))
    links = add(marks, "ol")
    for href, kind, text in [("cover.xhtml", "cover", "封面"), ("title.xhtml", "titlepage", ts.ui("扉页")),
                             ("nav.xhtml", "toc", ts.ui("目录")), ("ch01.xhtml", "bodymatter", "正文")]:
        if cover or kind != "cover":
            add(add(links, "li"), "a", text, href=href, kind=kind)
    return items


def _chapters(ts, toc):
    pkg, chapters = ts.package, reading_chapters(ts.plan)
    language = ts.languages[1]
    index = []
    for number, parts in enumerate(chapters, 1):
        ch = parts[0]
        filename = f"ch{number:02}.xhtml"
        body = pkg.page(filename, ch["title"], language, "chapter")
        body.set("class", "chapter")
        _masthead(body, ts.plan["metadata"]["title"], ch["title"])
        offset = 0
        for part in parts:
            ts.parallel(body, part, number, offset)
            offset += len(part["rows"])
        item = add(toc, "li", cls="chapter-item")
        add(item, "a", ch["title"], href=filename)
        notes = [entry for entry in ts.locations.values() if entry[0] == number]
        footer = [(ts.ui("目录"), "nav.xhtml")]
        if notes:
            name = f"notes{number:02}.xhtml"
            note_title = ch["title"] + ts.ui("注释")
            index.append((note_title, name, len(notes)))
            note_body = pkg.page(name, note_title, language, "footnotes", linear=False)
            note_body.set("class", "notes")
            _masthead(note_body, ch["title"], ts.ui("注释"))
            ts.footnotes(number, note_body)
            _footer(note_body, [("返回" + ch["title"], filename), (ts.ui("目录"), "nav.xhtml")])
            nested = add(item, "ol")
            add(add(nested, "li"), "a", ts.ui("注释") + f"　{len(notes)}", href=name, **{"aria-label": note_title})
            footer.append((ts.ui("本章注释"), name))
        if number < len(chapters):
            footer.append((chapters[number][0]["title"] + "　›", f"ch{number+1:02}.xhtml"))
        _footer(body, footer)
    return index


def _supplement(ts, spec, number, index):
    side = SIDES.index(spec["side"])
    sp = spec["spine"]
    book = ts.books[side]
    items = [p for p in book.blocks[sp] if (sp, p) not in book.note_blocks]
    visible = [p for p in items if (spec["side"], sp, p) not in ts.archive]
    images = book.images(sp)
    if items and not visible:
        # Never discard unrelated images simply because the text is promotional.
        codes = [n for n in images if "二维码" in n.get("alt", "") or "qrcode" in n.get("src", "").lower()]
        ts.images.update(codes)
        ts.counts["archived_images"] += len(codes)
        images = [n for n in images if n not in codes]
        if not images:
            return None
    if not visible and not images and spec["role"] != "notes":
        ts.counts["empty_pages"] += 1
        return None
    filename = f"extra{number:02}.xhtml"
    role = spec["role"]
    body = ts.package.page(filename, spec["title"], ts.languages[side],
                           "appendix" if role == "appendix" else "backmatter", linear=role == "appendix")
    body.set("class", "supplement " + role)
    caption = spec.get("caption", ts.ui("原书附录") if side == 0 else ts.ui("译本附录"))
    header = add(body, "header")
    add(header, "p", caption, cls="eyebrow", lang=ts.languages[1])
    if (visible and len(plain(book.blocks[sp][visible[0]])) <= 36
            and (role == "appendix" or spec.get("original_heading"))):
        ts.block(header, side, sp, visible.pop(0), "supplement_blocks", heading=True, chapter=filename)
    else:
        add(header, "h1", spec["title"])
    if role == "notes":
        links = add(body, "ol", cls="note-index")
        for title, href, count in index:
            add(add(links, "li"), "a", f"{title}　·　{count}", href=href, lang=ts.languages[1])
    for p in visible:
        ts.block(body, side, sp, p, "supplement_blocks", chapter=filename)
    if any(entry[0] == filename for entry in ts.locations.values()):
        add(body, "h2", ts.ui("注释"))
        ts.footnotes(filename, body)
    for image in images:
        if image not in ts.images:
            ts.picture(body, side, sp, image, inline=False)
    _footer(body, [(ts.ui("目录"), "nav.xhtml"), (ts.ui("版本说明"), "edition.xhtml")])
    return filename


def _back(ts, toc, index):
    refs = []
    body = ts.package.page("edition.xhtml", ts.ui("版本说明"), ts.languages[1], "colophon")
    for i, spec in enumerate(ts.plan["pages"], 1):
        name = _supplement(ts, spec, i, index)
        if name is None:
            continue
        if spec["role"] == "appendix":
            add(add(toc, "li", cls="extra-item"), "a", spec["title"], href=name)
        else:
            refs.append((spec, name))
    # Place the colophon before its non-linear source materials. Keep both
    # navigation formats in spine order even if the plan interleaves the roles.
    pages = ts.package.pages
    for name in ["edition.xhtml", *(href for _, href in refs)]:
        pages[name] = pages.pop(name)
    body.set("class", "edition")
    _masthead(body, ts.plan["metadata"]["subtitle"], ts.ui("版本说明"))
    add(body, "p", ts.ui("本册供个人对照阅读。正文依两种底本的顺序分组，原文在前，译文在后。"
                         "同一组内的段落可有分合，单语附文保留原貌。"))
    if ts.locations:
        add(body, "p", ts.ui("原书注解以“原”标示，译本注释以“译”标示。点按注号可查阅本章注释，点按回箭头返回原处。"))
    for paragraph in ts.plan["metadata"].get("edition_note", "").splitlines():
        if paragraph.strip():
            add(body, "p", paragraph.strip())
    item = add(toc, "li", cls="extra-item")
    add(item, "a", ts.ui("版本说明"), href="edition.xhtml")
    if refs:
        add(body, "h2", ts.ui("底本资料"))
        links = add(body, "ol", cls="note-index")
        nested = add(item, "ol", cls="references")
        for spec, href in refs:
            for container in (links, nested):
                add(add(container, "li"), "a", spec["title"], href=href)
    _footer(body, [(ts.ui("扉页"), "title.xhtml"), (ts.ui("目录"), "nav.xhtml")])


def publish(edition: Edition, plan: dict, output: Path, *, cover: Path | None = None,
            html: Path | None = None) -> dict:
    """Only publish after validating the independent inventory and all local links."""
    plan, accepted = apply_confirmed(edition, plan)
    ts = Typesetter(edition, plan)
    toc = _front(ts, cover)
    index = _chapters(ts, toc)
    _back(ts, toc, index)
    report = ts.finish()
    report["accepted_suggestions"] = accepted
    report["restored_references"] = plan.get("restored_references", [])
    report["counts"].update(chapters=len(reading_chapters(plan)), documents=len(ts.package.pages))
    report["inputs"] = edition.hashes
    report["alignment_coverage_before_layout"] = {
        key: book.coverage for key, book in zip(SIDES, edition.books)
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    # A file moved out of a private Windows temp directory keeps its restricted
    # ACL. Stage beside the destination so the reader inherits directory access.
    with NamedTemporaryFile(dir=output.parent, suffix=".epub", delete=False) as stage:
        path = Path(stage.name)
    try:
        ts.package.write(path, plan["metadata"], ts.languages, ":".join(edition.hashes.values()))
        report["links"] = audit_epub(path)
        if report["links"]["issues"]:
            raise ValueError(f"Failed internal links check {report['links']['counts']}")
        report["sha256"] = sha256(path.read_bytes()).hexdigest()
        if html:
            from bookalign.epub.offline import render_html

            payload = render_html(ts.package, plan["metadata"], ts.languages[1]).encode("utf-8")
            html.parent.mkdir(parents=True, exist_ok=True)
            html.write_bytes(payload)
            report["html_sha256"] = sha256(payload).hexdigest()
        path.replace(output)
    finally:
        path.unlink(missing_ok=True)
    return report
