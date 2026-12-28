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
| `chapters` | 每章含原书和译本的 spine 序号。原有共同章题、成对分节和锁定组受保护。 |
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
- 导出会核对每个字块的文字、振假名、图片去向、注释引用数与本地链接。空白、标记符号和自动生成的注号另行处理。检查 `flattened_inline_tags` 是否有需要人工恢复的样式或普通链接。正文配对是否准确仍要抽读。
- 在目标阅读器里点原注、译注、回箭头和目录，试读长段、引文、章首与章末。支持弹窗的阅读器可以就地显示脚注，也可进入本章独立注释页。可另用 [EPUBCheck](https://www.w3.org/publishing/epubcheck/) 检查文件规范。

## 支持范围

当前适合每章两边各一份文档的横排小说。两侧可由任意对齐器产生，须有能与原 EPUB 核对的 BookAlign 定位。只有纯文本、TSV 或导入后丢失原书定位时，可先用[双队列校对](proofreading.md)检查配对，无法凭空恢复注释和图片。

支持文档内或跨文档的显式注释地址、脚注容器的多段续文，以及能唯一匹配的星号数字式印刷注解。相同 ID 可以在不同文件中复用。共用一条注释时，以首次引用的章节为归属，保留多个返回入口。印刷注号重复、脚注缺失、正文结构不明或包含不支持的媒体时会停止构建，避免静默漏文。重排会重新生成样式和导航。复杂表格、固定版式、脚本、多媒体及逐页复刻不在当前支持范围内。
