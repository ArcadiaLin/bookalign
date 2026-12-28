"""Build two tiny original EPUBs with one real continuation and one misleading break."""

import argparse
from html import escape
from pathlib import Path

from ebooklib import epub


SOURCE = [
    (1, ["It was nearly dawn when the rain stopped.", "Clara crossed the yard and unlocked the shed.",
         "A white owl was asleep on the broken bicycle.", "The owl woke as she lifted the handlebars.",
         "It flapped twice and vanished into the trees.", "A feather lay on the seat."]),
    (2, ["That night the power went out again.", "The children sat on the kitchen floor.",
         "Clara lit the last candle and brought it to the table.", "The candle cast huge shadows on the wall.",
         "The children made shadow puppets with their hands.", "Someone began to sing."]),
    (3, ["At first light the wind died down.", "The children ran out to open the gate."]),
]
TARGET = [
    (1, ["天快亮时，雨才停了。", "克拉拉穿过院子，打开了棚屋的锁。", "一只白猫头鹰在坏了的自行车上睡着了。"]),
    (None, ["她刚抬起车把，猫头鹰就醒了。", "它拍了两下翅膀，消失在树丛里。", "车座上留着一根羽毛。"]),
    (2, ["那天晚上又停电了。", "孩子们坐在厨房的地板上。", "克拉拉点燃最后一支蜡烛，把它拿到桌上。"]),
    (None, ["这批海图由港务局于去年夏季印制。", "图中水深均以当地平均海平面为准。", "勘误表另寄。"]),
    (3, ["天刚亮，风就停了。", "孩子们跑出去开门。"]),
]


def write_example(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    paths = [directory / name for name in ("source.epub", "target.epub")]
    if any(p.exists() for p in paths):
        raise ValueError("Choose a fresh directory for both EPUBs")
    for path, language, pages in zip(paths, ("en", "zh"), (SOURCE, TARGET)):
        book = epub.EpubBook()
        book.set_identifier("bookalign-boundaries-" + language)
        book.set_language(language)
        book.set_title("After the storm" if language == "en" else "雨后")
        docs = []
        for i, (number, text) in enumerate(pages):
            title = (f"Chapter {number}" if language == "en" else f"第{number}章") if number else ""
            doc = epub.EpubHtml(title=title, file_name=f"page{i}.xhtml", lang=language)
            heading = f"<h1>{title}</h1>" if title else ""
            doc.set_content(heading + "".join(f"<p>{escape(line)}</p>" for line in text))
            docs.append(doc)
            book.add_item(doc)
        book.toc = tuple(docs)
        book.spine = docs
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        epub.write_epub(str(path), book)
    return paths


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    write_example(parser.parse_args().directory)
