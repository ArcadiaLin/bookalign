# 把对齐稿整理成阅读版

已有两本原始 EPUB 和一份带原书定位的 BookAlign 对齐 JSON，就能重排。运行时只需要基础依赖。可以使用句级或段落级结果，包含人工锁定的稿件也可以。原始对齐稿和两本书都保留原样。

## 离线试读

先用仓库的原创样书体验。示例输出到新目录。

```sh
uv run --locked python -m benchmarks.demo --output out/edition-demo
uv run --locked python -m bookalign.edition plan out/edition-demo/source.epub out/edition-demo/target.epub out/edition-demo/reviewed.json --output out/edition-demo/edition.json
uv run --locked python -m bookalign.edition build out/edition-demo/source.epub out/edition-demo/target.epub out/edition-demo/reviewed.json --plan out/edition-demo/edition.json --output out/edition-demo/reading.epub --report out/edition-demo/report.json --html out/edition-demo/reading.html
```

EPUB 依次排原文、译文，沿用阅读器的字体和亮暗设置。可选的单文件 HTML 内含全书和图片，宽屏并列，窄屏上下排列。阅读设置可以切换单语、字号与振假名。支持本地存储的浏览器会在本机保存阅读位置。两种成品以及包含书名、篇名的计划都应按私人书稿保管。

## 用自己的原书

```sh
uv run --locked python -m bookalign.edition plan books/source.epub books/target.epub out/alignment.json --output out/edition.json
```

打开计划，另存为 `out/edited.json`。原书、译本、对齐 JSON 的 SHA-256 记录在 `inputs`。换了底本、修改了对齐稿都要重新生成计划。

| 字段 | 可以调整的内容 |
| --- | --- |
| `metadata` | 书名、译名、副标题、作者、译者、注解署名、版本说明。署名和出版信息以原书为准。 |
| `chapters` | 每项含原书和译本的 spine 序号。`continues_previous` 表示续接上一项。原有共同章题、成对分节和锁定组受保护。 |
| `rows` | 一组写作 `[[原书段号], [译本段号]]`。段号从 0 开始，以各自的整份文档为单位，包含保留段。每侧的段落顺序及覆盖必须不变。 |
| `pages` | 保留所有附页，可以改标题、题签 `caption` 和同类附页的先后。正文后先排 `appendix`，再排版本说明。底本资料 `reference` 和注解索引 `notes` 可从目录查阅。 |
| `review.cases` | 先检查没有译文的段落、原先被过滤的文字和书后单语文档。确认有依据的 `proposal` 时将同一条记录的 `accept` 改为 `true`。 |
| `archive_candidates` | 只列带推广特征的重复段落。确属无关推广时，将核实过的坐标逐条复制到 `archive`。默认为空。 |

例如 `[[12], []]` 和 `[[], [15]]` 是相邻的两处单边段。原文、译文和相邻上下文都吻合时，可以改为一组 `[[12], [15]]`。遇到引语的提示语在译本中前置，可把相邻段组合成 `[[12, 13, 14], [15, 16]]`。两侧仍会各自依顺序呈现。真实的增译、删节或题记可以保留单边。

每个位置只选手动改组、确认建议中的一种。构建时会重算已确认建议，原段落有变化或建议冲突会报错。章节、分节、对齐任务边界和人工锁定均不能跨过。若要修改语义配对本身，请回到[对齐稿校对](proofreading.md)，重新生成阅读计划。

```sh
uv run --locked python -m bookalign.edition build books/source.epub books/target.epub out/alignment.json --plan out/edited.json --cover books/jacket.png --output out/reading.epub --report out/edition-checks.json --html out/reading.html
```

`--cover` 可传 PNG 或 JPEG，省略时以扉页开篇。底本中的书影和原始署名仍然占有独立页面。`--html` 可以省略。输出文件须与输入分开，已有的同名输出会被替换。

## 章题、诗行和编校记

先核对两侧的分组。在 `chapters` 的相应章节内可添加 `layout`。每项的 `row` 要逐字对应本章 `rows` 中的一整组段号。下面是四种用法，段号需按自己的计划填写。

```json
{
  "layout": [
    {"row": [[0, 1], [0]], "style": "title"},
    {"row": [[2, 3], [1]], "join": {"source": [3]}},
    {"row": [[4, 5], [2, 3]], "style": "verse"},
    {"row": [[], [4, 5]], "note": "译者序已说明这段补记的出处，所用原书在这里直接转入下一节。"}
  ]
}
```

- `title` 只用于章首双语组。已由程序保护的章题和分节无需再标。诗行用 `verse`，保留原有分行。
- `join` 写**接在上一段之后的段号**。例中原书第 3 号段接在第 2 号段后。只合并显示，段号和文字保留。不能跨组、跨插图，不能指向组内第一段。
- `note` 在组前插入一条纯文字编校记。建议写出可核对的依据。没有佐证时只描述手中两版的差异。修改分组后应同步检查 `layout`，过期或重复的记录会阻止构建。

阅读版会保留明确的独幅插图和紧跟它的图说。形如 `[3]` 的上标、注释段和返回链接能互相验证时，沿用原注号。序言中的本页注释随序言排放。正文注释可从原处跳转并返回。报告的 `plates`、`captions`、`continued_note_blocks`、`editorial_notes` 和 `joined_paragraphs` 分别计数。以上排版针对 `bookalign.edition build` 导出的 EPUB 和 HTML。

## 跨文件章节

如果两侧都是完整的编号章节，但多章、多卷都被文件边界打断，可以先[按连续章号重建工作本](structure-diagnostics.md#按连续章号重建工作本)。用工作本和对应的切片计划生成对齐稿，再将同一对工作本传给 `edition plan` 和 `edition build`。

同一章在一侧拆成两份时，先用 `python -m bookalign.plan` 生成段落计划。若两侧连续的章号能确定范围，中间多出的文件没有独立章号，组合后的段数更接近另一侧，程序会尝试切分。切点前后必须各有一组一对一对应，在前后各八段内还要分别找到与长度路径一致的双向词汇匹配。符合条件的两个任务都标记 `review_continuation`。先核对接缝和下一章标题，再使用这份计划。证据不足时检查 `unmatched`，必要时手写区间。

例如，译文的某章占两个文件。原文第 40 段是前一份的末段，第 41 段是后一份的首段。可以给原文侧第一项设 `"end_para": 40`，第二项设 `"start_para": 41`，两项分别配对不同的译文文件。这里的段号从 0 开始，包含保留段。生成新对齐稿后再运行 `bookalign.edition plan`。旧稿若已把两份配给不同章节，应先修正对齐关系。

阅读计划仍保留每个文件的段号。构建时，同一份原文对应的连续译文文件共用章题、目录入口和注释页，反过来也适用。单边段落须能通过唯一的配对或 `job_id` 判定所属文件。不同文件间的切片边界、锁定行和 `continues_previous` 均受保护。

## 复原缺失的印刷注号

默认遇到未配对的印刷注解会报错。确认底本有孤立的漏标后，可在 `bookalign.edition plan` 命令加 `--restore-printed-notes`。仅当相邻两枚正文注号在同一文档、恰好缺一号、注解条目相邻且编号连续时，程序才查找缺号条目开头带振假名的词。字形和读音在两枚注号之间必须唯一匹配。缺词、异读或多处命中都会保留报错。

检查计划中的 `restored_references`，其中 `note` 是注解坐标，`after_ruby_in` 是正文段落坐标，`between` 是相邻注解坐标。构建时会重新计算并比对，报告保留记录。只在阅读版里补链接，不改写原 EPUB。

## 哪些事情交给模型

规则先处理可确定的章题、分隔符、注号、反向链接和署名位置。DM 只判断剩余的附文归类和单边段落的处置方向。它看到的是长度、数量、引语、注号、停顿和重复推广等特征，问题与候选固定。书名、正文、文件路径、原始标签、图片和向量都不随请求发送。

```sh
uv run --locked python -m bookalign.edition plan books/source.epub books/target.epub out/alignment.json --dm gemini --env-file .env --max-requests 2 --cache-dir out/edition-cache --output out/advice.json
uv run --locked python -m bookalign.edition plan books/source.epub books/target.epub out/alignment.json --dm gemini-replay --cache-dir out/edition-cache --output out/replayed.json
```

第一条显式开启收费服务。默认最多两次请求，每批最多六个问题。另可选 `jev`、`replay` 或默认的 `off`。预算、预留和缓存机制沿用[复核适配器](decision-review.md)。用量见 `review.usage`。请求失败、超预算和缺少缓存时保留原计划和待查坐标。重建全程离线。

结构特征无法证明语义相同。短篇后记可能被误判为版本记录，重复的对话也可能造成误配。模型概率只表达选项间的偏好。对照原书确认后再采纳。模型不能确认自己的提议、生成译文、删除正文或直接归档内容。

## 如何验收

- `alignment_coverage_before_layout` 显示旧稿与本次原书抽取的差异。书后解说可能从未进入旧稿。
- `counts`、`blocks_accounted`、`archived` 记录成书去向。只有显式归档的推广段和对应二维码会从阅读版隔离，原始内容留在底本。报告中的 `accepted_suggestions` 记录确认后实际应用的改动。
- 导出会核对每个字块的文字、振假名、图片去向、注释引用数与本地链接。段内空格也会核对，段首尾空白、标记符号和自动生成的注号另行处理。检查 `flattened_inline_tags` 是否有需要人工恢复的样式或普通链接。正文配对是否准确仍要抽读。
- 在目标阅读器里点原注、译注、回箭头和目录，试读长段、引文、章首与章末。支持弹窗的阅读器可以就地显示脚注，也可进入本章独立注释页。可另用 [EPUBCheck](https://www.w3.org/publishing/epubcheck/) 检查文件规范。

## 支持范围

当前适合横排小说，支持一对一、一对多或多对一的相邻文档切片。一个对齐组跨越多份文档或文档间存在多对多关系时，须先整理切片。两侧可由任意对齐器产生，须有能与原 EPUB 核对的 BookAlign 定位。只有纯文本、TSV 或导入后丢失原书定位时，可先用[双队列校对](proofreading.md)检查配对，无法凭空恢复注释和图片。

支持文档内或跨文档的显式注释地址、脚注容器的多段续文，以及能唯一匹配的星号数字式印刷注解。相同 ID 可以在不同文件中复用。共用一条注释时，以首次引用的章节为归属，保留多个返回入口。印刷注号重复、脚注缺失、正文结构不明或包含不支持的媒体时会停止构建，避免静默漏文。重排会重新生成样式和导航。复杂表格、固定版式、脚本、多媒体及逐页复刻不在当前支持范围内。
