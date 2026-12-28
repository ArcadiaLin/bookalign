"""Local checks of XHTML link destinations in a finished EPUB."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit
from zipfile import ZipFile

from lxml import etree


def audit_epub(path: str | Path) -> dict:
    """Inspect local links and IDs without fetching anything or extracting the archive."""
    problems = []
    targets = {}
    links = []
    with ZipFile(path) as archive:
        names = set(archive.namelist())
        for name in sorted(names):
            if not name.lower().endswith((".xhtml", ".htm", ".html")):
                continue
            parser = etree.XMLParser(recover=True, no_network=True, resolve_entities=False)
            try:
                root = etree.fromstring(archive.read(name), parser)
            except etree.XMLSyntaxError:
                root = None
            if parser.error_log or root is None:
                problems.append({"kind": "invalid_xml", "document": name})
            if root is None:
                continue
            ids = Counter(root.xpath("//@id"))
            for value, count in ids.items():
                if count > 1:
                    problems.append({"kind": "duplicate_id", "document": name, "id": value, "count": count})
            for value in root.xpath('//*[local-name()="a"]/@name'):
                ids.setdefault(value, 1)
            targets[name] = ids
            base = root.xpath('string(//*[local-name()="base"]/@href)')
            for node in root.xpath('//*[local-name()="a" or local-name()="area"][@href]'
                                   ' | //*[local-name()="img"][@src] | //*[local-name()="image"]'):
                tag = etree.QName(node).localname
                image = tag in ("img", "image")
                href = (node.get("src") if tag == "img" else
                        node.get("href", node.get("{http://www.w3.org/1999/xlink}href", ""))).strip()
                try:
                    uri = urlsplit(urljoin(urljoin("/" + name, node.base or base), href))
                except ValueError:
                    problems.append({"kind": "invalid_link", "document": name, "href": href})
                    continue
                if uri.scheme or uri.netloc:
                    continue
                dest = unquote(uri.path).lstrip("/")
                if image:
                    if not href or dest not in names:
                        problems.append({"kind": "missing_image", "document": name, "href": href})
                else:
                    links.append((name, href, dest, unquote(uri.fragment)))

    for name, href, dest, anchor in links:
        if dest not in names:
            kind = "missing_document"
        elif anchor and dest in targets and not anchor.startswith("epubcfi("):
            count = targets[dest][anchor]
            if count == 1:
                continue
            kind = "missing_anchor" if count == 0 else "ambiguous_anchor"
        else:
            continue
        problems.append({"kind": kind, "document": name, "href": href})

    return {
        "documents": len(targets),
        "local_links": len(links),
        "counts": dict(Counter(p["kind"] for p in problems)),
        "issues": problems,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("epub", type=Path)
    parser.add_argument("--output", type=Path, help="Write the full audit to JSON.")
    args = parser.parse_args()
    report = audit_epub(args.epub)
    if args.output:
        if args.output.resolve() == args.epub.resolve():
            parser.error("Report path must differ from the EPUB")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "issues"}))
    if report["issues"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
