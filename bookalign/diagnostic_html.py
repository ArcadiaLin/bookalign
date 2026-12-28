"""Self-contained preflight page. Include short, local excerpts only in the HTML."""

from collections import defaultdict
from html import escape
from pathlib import Path

from lxml import etree

from bookalign.diagnostics import SIDES
from bookalign.epub.structure import _ruby_key

_LABELS = {"source": "原文", "target": "译文"}
_PRIORITY = {"high": "优先检查", "review": "待核对", "info": "已安排"}
_MESSAGES = {
    "no_pairs": ("没有双侧任务", "请先核对两版的目录和正文范围。即使单侧保留了全部文字，也还没有建立正文对应关系。"),
    "fragmented": ("两版的文件切分相差很大", "先核对卷、章和目录。若各卷从第一章起连续编号，可用 rechapter 生成工作本，按章重查。暂缓用模型逐对复查。"),
    "chapter_conflict": ("章号与配对冲突", "核对上下章的起点。若上一章跨文件，先处理那一处接缝。"),
    "multiple_chapters": ("一个文件中有多个章题", "按第二个及后续章题切片，确认没有把目录当成正文。"),
    "number_gap": ("一侧跳过章号", "查看前后章之间是否有无标题的正文，再查两版目录和删节说明。"),
    "split_applied": ("计划已按接缝切分", "对读接缝前后的两组段落。确认后可在阅读版中把两份文档排成同一章。"),
    "split_manual": ("计划已手工切分", "已按候选切点分段。局部词汇依据有限，请抽查接缝。"),
    "middle_retained": ("中间文件已单独保留", "该文件没有参与正文配对。确认它确实属于单侧内容即可。"),
    "notes_omitted": ("计划遗漏了注释内容", "检查切片边界和 include_retained。请把释文保留在对应的文件中。"),
    "split_conflict": ("一章可能跨两个文件", "按建议段号检查切片，下一章从它自己的章题重新开始。"),
    "split_uncertain": ("中间文件是否续接存疑", "核对两侧的末段与首段。若是独立附文，可单列为一侧保留。"),
    "notes_as_body": ("注解参与了正文配对", "把注解从正文任务中分离，单独保留。检查另一侧正文实际属于哪一章。"),
    "prose_as_notes": ("带注号的正文被排除", "检查 exclude_note_like。保留注号所在正文，只把注释本身分离。"),
    "empty_pair": ("一侧没有可对齐的正文", "检查切片边界和过滤项。确为单边材料时填写 retain_reason。"),
    "paratext_pair": ("附文可能配到了正文", "对读标题和开头。确属不同材料时，拆成独立任务。"),
    "partial_slice": ("切片之间漏选正文", "补齐起止段号，或单列带有保留原因的任务。"),
    "unselected_body": ("正文还有未选范围", "按原书顺序安排任务。译本可能合章、拆章或删节，先核对前后文。"),
    "unselected_edge": ("书前书后或附文尚未安排", "核对扉页、序跋与注释。确实不用配对的内容，可填写 retain_reason 单边保留。"),
    "short_pair": ("短页的文字量相差很大", "检查是否把扉页、版本说明或署名当成相互对应的正文。"),
    "uneven_counts": ("两侧段落数相差悬殊", "检查文件边界和分段习惯。段数差异本身不能证明漏译。"),
    "length_outlier": ("这一段的篇幅比例异常", "先核对两端，再检查中段增删、合章或版本差异。首尾吻合仍可能有删节。"),
    "note_scan_incomplete": ("注释检查未能完成", "原始 XML 与抽取位置无法对应。请先检查 EPUB 结构，本侧没有完整注释统计。"),
    "note_markup_recovered": ("原始 XML 需要修复", "本文件用容错解析检查了注释。阅读版仍要求原始 XML 可严格读取。"),
    "note_orphan": ("有注释找不到引用", "核对注释标识和正文中的引用链接，注意跨文件链接的相对路径。"),
    "note_no_id": ("注释缺少定位标识", "检查注释容器和段落的 id。"),
    "note_duplicate_id": ("注释标识重复", "检查同一文件内的重复 id，并核对引用目标。"),
    "note_broken_link": ("注号找不到目标", "核对正文中的注释链接与目标容器，正文应留在原位。"),
    "printed_ambiguous": ("星号找不到唯一释文", "核对印刷注号和注解表，重号时请检查分卷方式。"),
    "printed_repeated": ("同一印刷注号被多次引用", "检查是否在不同章节重新编号。阅读版要求印刷注号一一对应。"),
    "printed_orphan": ("印刷注解缺少明确引用", "核对原书中的星号和释文。证据不足，暂不建议补注号。"),
    "printed_gap": ("印刷注号疑似脱落", "核对词形和读音。确认后，可在 edition plan 加 --restore-printed-notes 恢复引用。"),
}
_REASONS = {"offline": "本次仅做离线预检", "check_structure_first": "先核对整本书的章节切分",
            "budget": "已到预算上限", "cache_miss": "本地没有对应缓存", "backend_error": "请求失败",
            "backend_stopped": "已停止请求", "invalid_cache": "缓存无效", "oversized_window": "片段过长",
            "cache_write_failed": "缓存写入失败"}


def _why(f):
    e, code = f["evidence"], f["code"]
    if code.startswith("split_") or code == "middle_retained":
        if "boundary" in e:
            prefix = "T" if e["split_side"] == "source" else "S"
            other = "T" if prefix == "S" else "S"
            verb = "计划切点" if e["applied"] else "候选切点"
            return (f'{verb}在 {prefix}{e["whole"]} 段号 {e["boundary"]}，另一侧为 {other}{e["second"]} 的首段。'
                    f'接缝前后各 8 个段落中，分别找到 {e["before"]} 和 {e["after"]} 个双向词汇锚点。')
        return {"counts": "合并后的段数没有充分支持切分。", "search_limit": "这次局部搜索超出计算上限。",
                "closed": "长度路径在接缝两侧没有连续的一对一配对。"}[e["status"]]
    if code == "chapter_conflict":
        return f'两版都能找到第 {e["number"]} 章，对应的{_LABELS[e["expected_side"]]}文件应为 {e["expected_spine"]}。'
    if code == "printed_gap":
        a, b = e["between"]
        return f'相邻注解的段号为 {a[1]} 和 {b[1]}。两次引用之间，只有一处的词形和假名读音同时与释文吻合。'
    if code == "number_gap":
        return f'{_LABELS[e["missing_on"]]}未识别到第 {e["number"]} 章的独立章号。'
    if code == "length_outlier":
        return f'译文与原文字数比为 {e["ratio"]:.2f}，书中 {e["sample"]} 组可比较任务的中位数为 {e["median"]:.2f}。'
    if code == "notes_as_body":
        return f'当前任务中有 {len(e["source_notes"]) + len(e["target_notes"])} 段带编号的印刷注解。'
    if code == "prose_as_notes":
        return f'当前任务中有 {len(e["source_excluded"]) + len(e["target_excluded"])} 段带注释特征的正文被排除。'
    if code == "fragmented":
        return f'两侧有可对齐文字的文件分别为 {e["documents"][0]} 和 {e["documents"][1]} 份，计划中有 {e["paired"]} 组双侧任务。'
    for key, unit in (("characters", "字"), ("paragraphs", "段")):
        if key in e:
            values = e[key]
            if isinstance(values, int):
                return f"共 {values} {unit}没有进入任务。"
            return f"原文 {values[0]} {unit}，译文 {values[1]} {unit}。"
    return ""


def _loc(side, loc):
    label = ("S" if side == "source" else "T") + str(loc[0])
    if len(loc) > 1:
        label += f" · 段 {loc[1]}"
    if len(loc) > 2 and loc[1] != loc[2]:
        label += f"–{loc[2]}"
    return label


def _excerpt(text, end, term):
    if term and text.count(term[0]) == 1:
        word, reading = term
        left, right = text.split(word)
        highlight = f"<mark><ruby>{escape(word)}<rt>{escape(reading)}</rt></ruby></mark>"
        return (("…" if len(left) > 85 else "") + escape(left[-85:]) + highlight +
                escape(right[:85]) + ("…" if len(right) > 85 else ""))
    if len(text) > 260:
        text = "…" + text[-260:] if end else text[:260] + "…"
    return escape(text)


def _previews(f, books):
    e = f["evidence"]
    for side in SIDES:
        locs = f.get(side, [])
        term = None
        if locs and f["code"] == "printed_gap":
            sp, p = locs[0]
            # Only display the recovered base and reading, never the original XHTML.
            raw = books[side][sp][p].raw_html
            tree = etree.HTML(raw, parser=etree.HTMLParser(no_network=True)) if raw else None
            if tree is not None and (ruby := tree.find(".//ruby")) is not None:
                term = _ruby_key(ruby)
        for i, loc in enumerate(locs):
            sp = loc[0]
            blocks = books[side][sp]
            caption, end = _LABELS[side], False
            if "boundary" in e:
                end = i == 0
                caption += " · " + ("接缝前" if end else "接缝后")
            if f["code"] == "printed_gap":
                caption += " · " + ("释文" if i == 0 else "可能的引用处")
            points = [loc[1] if len(loc) > 1 else next(iter(blocks), 0)]
            if samples := f.get("decision", {}).get("samples", {}).get(side):
                if f["code"] == "length_outlier":
                    points = [p for _, p in samples]
            for j, p in enumerate(points):
                if p not in blocks:
                    continue
                position = _loc(side, [sp, p] if len(points) > 1 else loc)
                excerpt = _excerpt(blocks[p].text, end or j, term)
                yield f'<div class="preview"><b>{caption}</b> <code>{position}</code><p>{excerpt}</p></div>'


def _advice(f):
    dm = f.get("decision")
    if not dm:
        return ""
    if "choice" in dm:
        labels = {"consistent": "两处吻合", "conflict": "发现分歧", "unclear": "证据不足"}
        choice = dm["choice"]
        origin = "缓存" if dm["origin"] == "cache" else "本次请求"
        text = f'{origin} · {labels[choice]} · 模型概率 {dm["probabilities"][choice]:.1%}，仍需人工核对'
    else:
        text = _REASONS.get(dm["reason"], "仍需人工核对")
    return f'<div class="advice">DM 复核　{text}</div>'


def _panels(report, books):
    menu, detail, links = [], [], {}
    for i, f in enumerate(report["findings"], 1):
        code, level = f["code"], f["priority"]
        title, action = _MESSAGES[code]
        for j in f["jobs"]:
            links.setdefault(j, i)
        points = [_loc(k, loc) for k in SIDES for loc in f.get(k, [])]
        subtitle = "　".join(points[:2]) or "整本书"
        if len(points) > 2:
            subtitle = f"{points[0]} 等 {len(points)} 处"
        if choice := f.get("decision", {}).get("choice"):
            subtitle += "　·　DM " + {"conflict": "有分歧", "consistent": "吻合", "unclear": "存疑"}[choice]
        menu.append(f'<a class="item {level}" href="#case-{i}" data-level="{level}">'
                    f'<span>{_PRIORITY[level]}</span> {title}<small>{subtitle}</small></a>')
        cards = list(_previews(f, books))
        # Pair the two sides horizontally, with the second excerpt underneath.
        if len(cards) == 4 and (code == "length_outlier" or "boundary" in f["evidence"]):
            cards[1], cards[2] = cards[2], cards[1]
        excerpts = '<div class="grid">' + "".join(cards[:4]) + "</div>" if cards else ""
        if len(cards) > 4:
            excerpts += (f"<details><summary>展开其余 {len(cards)-4} 处</summary>"
                         '<div class="grid more">' + "".join(cards[4:]) + "</div></details>")
        jobs = "".join(f'<a href="#job-{j}">任务 {j} ↘</a>' for j in f["jobs"])
        detail.append(f'<article id="case-{i}" class="{level}" tabindex="-1"><div class="eyebrow">'
                      f'<span>{_PRIORITY[level]}　{i:02} / {len(report["findings"]):02}</span>{jobs}</div>'
                      f'<h2>{title}</h2><p>{_why(f)}</p>{excerpts}{_advice(f)}'
                      f'<div class="tip"><b>下一步</b>{action}</div></article>')
    return "".join(menu), "".join(detail), links


def _table(report, books, links):
    for row in report["jobs"]:
        i = row["index"]
        cells = []
        for side in SIDES:
            if side not in row:
                cells.append('<td class="missing">—</td>')
                continue
            part = row[side]
            sp, a, _ = part["range"]
            text = books[side][sp][a].text
            preview = escape(text[:32] + ("…" if len(text) > 32 else ""))
            cells.append(f'<td><code>{_loc(side, part["range"])}</code>　{part["body"]} 段'
                         f'<small>{preview}</small></td>')
        status = "双侧" if all(k in row for k in SIDES) else "单侧保留"
        if i in links:
            status = f'<a href="#case-{links[i]}">查看依据 ↑</a>'
        yield f'<tr id="job-{i}"><td>{i:02}</td>{"".join(cells)}<td>{status}</td></tr>'


def render_diagnostics(source, target, report):
    """All dynamic prose is escaped. Scripts never evaluate book content or open book links."""
    from string import Template

    books = {k: defaultdict(dict) for k in SIDES}
    for k, view in zip(SIDES, (source, target)):
        for r in view.paragraph_segments:
            s = r.segment
            books[k][s.chapter_idx][s.paragraph_idx] = s
    menu, details, links = _panels(report, books)
    coverage = report["coverage"]
    missing = [coverage[k]["unselected_body_count"] for k in SIDES]
    notes = []
    for k in SIDES:
        n = report["notes"][k]
        text = "未完成检查" if n is None else (
            f'链接注释 {n["explicit"]} 条，引用 {n["explicit_links"]} 次　·　'
            f'印刷注释 {n["printed"]} 条，引用 {n["printed_links"]} 次')
        notes.append(f'<div><b>{_LABELS[k]}</b> {text}</div>')
    pairs = sum(all(k in row for k in SIDES) for row in report["jobs"])
    filters = ['<button data-filter="all" aria-pressed="true">全部</button>']
    for level, label in _PRIORITY.items():
        if count := report["counts"].get(level):
            filters.append(f'<button data-filter="{level}" aria-pressed="false">{label} {count}</button>')
    languages = {"ja": "日文", "zh": "中文", "zh-Hant": "繁体中文", "zh-Hans": "简体中文", "en": "英文", "es": "西班牙文"}
    lang = [escape(languages.get(view.language, view.language)) for view in (source, target)]
    template = Template(Path(__file__).with_name("diagnostic_template.html").read_text(encoding="utf-8"))
    return template.substitute(
        pair=f"{lang[0]}　/　{lang[1]}", jobs=len(report["jobs"]), paired=pairs, single=len(report["jobs"])-pairs,
        missing=sum(missing), left=missing[0], right=missing[1], total=len(report["findings"]),
        high=report["counts"].get("high", 0), check=report["counts"].get("review", 0),
        candidates=report["planned_questions"], requests=report["usage"]["requests"],
        filters="".join(filters) if menu else "", menu=menu,
        panels=details or '<article><h2>未发现规则覆盖范围内的结构疑点</h2><p>仍请抽查正文开头、接缝与单侧材料。</p></article>',
        table="".join(_table(report, books, links)), notes="".join(notes),
    )
