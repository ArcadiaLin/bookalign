# BookAlign

把一本外语原著 EPUB 和它的正式译本做成一本双语 EPUB。译文可以跟在原文段落下面，也可以按句交错排版。BookAlign 使用你提供的译文，不生成翻译。

**普通电脑就能做段落对照。** 安装基础依赖后，抽取、对齐、校对和重建都可离线运行，无需 GPU、模型权重或 API 密钥。项目主要面向日中、英中小说。句级对齐保留 Bertalign 和 LaBSE 路线。

[结构诊断](docs/structure-diagnostics.md) · [双队列校对](docs/proofreading.md) · [整理成书](docs/reading-edition.md) · [小窗口复核](docs/decision-review.md) · [Agent Skill](skills/bookalign-labse/SKILL.md) · [评测与数据](benchmarks/README.md) · [技术说明](TECHNICAL.md) · [演进路线](docs/roadmap.md)

## 先试一把

在仓库根目录使用 Python 3.12 和 uv。第一次安装依赖需要下载软件包。下面的小样由仓库里的原创日中短篇段落生成。

```sh
uv sync --locked
uv run --locked python -m benchmarks.demo
```

打开 `out/bookalign-demo/review.html`，试试给两段错位的文字重新配对。可以把同目录的 `example-edits.json` 拖入页面查看示例答案。用阅读器比较 `draft.epub` 和 `reviewed.epub`，查看删节、增译和合段的变化。示例补丁来自预先写好的标注。再次运行可用 `--output out/another-demo` 指定新目录。

## 用自己的两本书

把文件放到 `books/`，以下示例用日文原著和中文译本。英文原著把 `--source-lang ja` 改成 `--source-lang en`。每次制作建议使用新的输出目录。

### 1. 做段落初稿

```sh
uv run --locked bookalign books/source.epub books/target.epub out/draft.epub --source-lang ja --target-lang zh --aligner length-rules --alignment-json-output out/alignment.json --report-json out/checks.json
```

**请显式指定 `--aligner length-rules`。** 为兼容旧命令，省略 `--aligner` 仍调用 Bertalign，默认设备为 CUDA。

| 选项 | 适合的任务 | 需要的环境 |
| --- | --- | --- |
| `length` | 比较纯长度算法的表现 | 基础安装 |
| `length-rules` | 用长度、标点、数字和注释提示生成段落初稿 | 基础安装 |
| `length-anchors` | 另用两侧少见的相同词或汉字寻找对应位置，适合试验日中小说 | 基础安装 |
| `bertalign` | 使用多语句向量和动态规划，支持句级交错阅读 | `align` 依赖组及模型 |

检查 `out/checks.json` 的 `coverage.complete` 和 `epub.counts`。前者表示两侧抽取到的正文有去向，后者汇总本地链接与文档问题。单边内容和保留在附录的段落也计入覆盖。**覆盖完整仍可能整段错配。** 请抽查正文开头、章节切换、连续对白和注释。

### 2. 章节对应有问题时先改计划

如果两版前言不同、合并了章节，或出现整章错位，先生成可编辑的计划。结构清晰且初稿正常时可以直接进入校对。

```sh
uv run --locked python -m bookalign.plan books/source.epub books/target.epub --source-lang ja --target-lang zh --output out/slices.json --diagnostics out/structure.json --html out/structure.html
```

打开 `out/structure.html`，优先核对章号冲突、漏选和注解误配。页面含本地片段，`structure.json` 只记录位置、计数和判断依据。默认不联网。编辑计划后，用 `--check-plan out/edited-slices.json` 替换 `--output out/slices.json` 并换两个报告文件名即可重查。需要完整正文时可另加 `--extract-dir out/extracts`。详见[结构诊断与离线 DM 示例](docs/structure-diagnostics.md)。

计划里先看 `unmatched` 和带 `flags` 的任务。`review_continuation` 表示一章可能跨两个文件，先核对前一份的末段、后一份的首段和下一章标题。根据两侧正文核对 `jobs`。同一章可以分成多个连续区间，`start_para` 和 `end_para` 从 0 开始，两端都包含。译者序等单边内容可单列为一个任务，例如 `{"job_id":"preface","granularity":"paragraph","target":{"chapter_id":"实际章节ID"},"retain_reason":"译者序"}`。确认所有未匹配章节都应原样保留时，可在**生成新计划**时加 `--keep-unmatched`。

```sh
uv run --locked bookalign books/source.epub books/target.epub out/planned.epub --source-lang ja --target-lang zh --slice-plan-json out/slices.json --aligner length-rules --alignment-json-output out/planned.json --report-json out/planned-checks.json
```

后续校对改用 `out/planned.json`。正文漏选时，默认拒绝完整导出。只做局部预览可以加 `--allow-partial`。重叠、乱序或书籍版本不符仍会报错。[切片示例](skills/bookalign-labse/references/production-workflow.md) 提供合章和附文处理方法。

遇到一份文件塞进好几章、同一章又横跨多份文件时，如果两边章号完整，可以[按连续章号重建工作本](docs/structure-diagnostics.md#按连续章号重建工作本)。下面的命令只写入新目录。之后用其中的两本 EPUB 和 `slices.json` 一起对齐，原书留作核对。

```sh
uv run --locked python -m bookalign.rechapter books/source.epub books/target.epub --source-lang es --target-lang zh --output-dir out/working
```

### 3. 本地校对，再从 JSON 重建

```sh
uv run --locked python -m bookalign.review out/alignment.json --output out/review.json --html out/review.html
```

打开 `out/review.html`，比较候选、手工拆合或输入配对关系。`1:2` 表示一段原文对应两段译文，`1:0` 表示仅原文。只确认看过的窗口。**关页前导出补丁**，将下载的 JSON 保存为 `out/edits.json`。页面也可重新导入同一版本的补丁。

```sh
uv run --locked python -m bookalign.corrections out/alignment.json out/edits.json --output out/reviewed.json
uv run --locked bookalign books/source.epub books/target.epub out/reviewed.epub --alignment-json-input out/reviewed.json --report-json out/reviewed-checks.json
uv run --locked python -m bookalign.epub.audit out/reviewed.epub --output out/links.json
```

补丁只能重组已有句段。确认过的窗口会锁定，下一轮复查自动跳过。要撤销，保留原始 JSON，重新导入并导出所需的确认项。只改样式可直接用已有 `--alignment-json-input`，无需重跑对齐。

## 给排好的书再校对一遍

`bookalign.proofread` 可以接在任意对齐器后面。先比章节，发现可疑时与邻章对照。再按段落找连续错位，让原文和译文独立往前走。检查句级初稿时，页面和补丁仍保留原句数。确认后才会写入新的 JSON。

```sh
uv run --locked python -m bookalign.proofread out/alignment.json --focus --output out/proof-plan.json --html out/proof-plan.html
uv run --locked python -m benchmarks.proofread_eval --output out/proofread-demo
```

第一条只做本地预检。去掉 `--focus` 可估算全查。第二条独立演示 Gemini 如何检查同一故事的两种初稿，全程离线。打开 `out/proofread-demo/labse/review.html`，点「有分歧」查看被并入上一段的增译。对照 `length/review.html` 的连续错位和 `clock-swapped/review.html` 的换章提示。

计划先抽检、再决定是否全查时，可将 `--focus` 换成 [`--follow-drift`](docs/proofreading.md#从抽检追到错位边界)。它按全查的批次抽检，在连续分歧触到边界时向两边各追查至多一批。之后切换到全查，已完成的逐行批次可复用。

旧初稿还可以加 `--books books/source.epub books/target.epub`，先在本地查出从未进入配对或保留清单的正文。确认整份文档应单独保留后，可用 [`retain-unmatched`](docs/proofreading.md#对照原书补查覆盖) 另存补全的初稿。

已有 TSV、JSONL 或纯文字双语 EPUB 时，用 `bookalign.parallel` 导入。范围、费用、启用模型和确认步骤见[双队列校对手册](docs/proofreading.md)，实测用量和误报见[重放记录](benchmarks/proofread_replay/README.md)。

## 把已有对齐稿整理成书

可以用两本原书和已有的 BookAlign JSON 生成阅读版。若一侧的一章拆成了相邻文档，先在切片计划里配对，再把这些切片排成同一章。它按原书位置还原被分开的段落，合并对应的章题与分节，给两套注释建立章内往返链接。解说、译后记、年谱和版本资料可以分开编排。

```sh
uv run --locked python -m bookalign.edition plan books/source.epub books/target.epub out/alignment.json --output out/edition.json
uv run --locked python -m bookalign.edition build books/source.epub books/target.epub out/alignment.json --plan out/edition.json --output out/reading.epub --report out/edition-checks.json --html out/reading.html
```

两条命令默认离线。先检查计划里的 `chapters`、`pages` 和 `review.cases`。可选的 DM 仅根据结构特征建议归位，正文和书名留在本地。封面、确认方式、支持的注释格式与限制见[整理成书](docs/reading-edition.md)。

## 让 Agent 协助处理疑点

[bookalign-labse](skills/bookalign-labse/SKILL.md) 可以独立分发。适合章节编号漂移、脚注混入正文、一个文档包含多个章节等需要检查上下文的情形。可以这样交代 Agent。

> 用 $bookalign-labse 把这两本 EPUB 做成日中段落对照。只在本地运行，先核对选章，给我一份初稿和最值得校对的几处片段。

```sh
uv run --locked python skills/bookalign-labse/scripts/check_environment.py --core-only --json
uv run --locked python skills/bookalign-labse/scripts/smoke_test.py --json
```

Skill 的构建脚本需要切片计划或已有对齐结果。`--compact` 只打印数量和路径，`scripts/inspect_review.py` 可按窗口和字数取样。详细用法见 [Skill 制作流程](skills/bookalign-labse/references/production-workflow.md)。

### 可选的决策模型复核

默认只用本地规则挑出低代价差、可疑拆合和单边缺失，再对平稳段落稀疏抽检。以下命令**只估算发送量**，不会发请求。

```sh
uv run --locked python -m bookalign.review out/alignment.json --mode audit --output out/audit-plan.json
```

- `audit` 把多处现有配对放进一次请求，每处只判断是否对应。
- `cascade` 先筛查，只对同意概率低于 0.5 的窗口追问逐段配对。低把握的备选须人工判断。
- `links` 逐段选择译文范围，`paths` 比较整条配对路径。两者可以给出建议。
- `--dm off` 为默认。`--dm gemini-replay` 和 `--dm replay` 分别仅读 Gemini 和 Jev 缓存。显式启用 `--dm gemini --env-file .env` 或 `--dm jev` 会发送选中的正文片段并可能收费。使用前请阅读[预算、隐私和概率说明](docs/decision-review.md)。

**免密钥体验 Gemini。** 仓库提供了 [12 个原创片段的实测记录](benchmarks/gemini_replay/README.md)。以下两步可离线打开含模型判断的校对页。第一步只需执行一次，已存在的文件不会被覆盖。

```sh
uv run --locked python -m benchmarks.decision_eval out/dm/fixture.json
uv run --locked python -m bookalign.review out/dm/fixture.json --output out/dm/report.json --html out/dm/review.html --mode cascade --followup-batch-size 4 --dm gemini-replay --cache-dir benchmarks/gemini_replay
```

打开 `out/dm/review.html`，点击「有分歧」并切换到「模型备选（证据不足）」。这次回放中的 6 个备选都与标注一致，均未超过建议阈值。模型不会自动修改配对。另有[同粒度 LaBSE 对照](benchmarks/README.md#新增的双向校对与-labse-对照)。现有小样本尚不能推断小说整书效果。

## 句级对齐与版式

已有 LaBSE 权重时，传入本地目录可避免按模型名在线查找。以下示例在 CPU 上运行句级模型，已配好 CUDA 时可换成 `--device cuda`。

```sh
uv run --locked --group align bookalign books/source.epub books/target.epub out/inline.epub --aligner bertalign --model-name /path/to/LaBSE --device cpu --writeback-mode inline --alignment-json-output out/sentences.json
```

默认 `--builder-mode source_layout --writeback-mode paragraph --layout-direction horizontal`，在原著段落下面回写译文。`--layout-direction source` 保留原阅读方向。`inline` 需要句级结果，使用切片时也要加 `--granularity sentence` 生成新计划。`--builder-mode simple` 另建纯文本对照版和保留内容附录，适合排查配对。

## 效果展示

以下是历史版本在 Flow 中的阅读效果，分别为《金阁寺》句级、段落级和《哈利波特》段落级。

![《金阁寺》句子级对齐](docs/images/kinkaku-inline.png)
![《金阁寺》段落级对齐](docs/images/kinkaku-paragraph.png)
![《哈利波特》段落级对齐](docs/images/harry-potter-paragraph.png)

## 已知限制

- 章节建议会受前后附文、目录和碎片化 XHTML 影响。文学译本的重排、删节和等长错位可能绕过本地检查。诗歌、公式和图文混排仍需人工检查。
- 链接扫描只覆盖部分文档结构和本地跳转，无法替代阅读器实测。句内交错对定位和嵌套标签尤其敏感。
- 抽取文件、切片清单、对齐 JSON、校对 HTML 和生成的 EPUB 可能包含正文。请把个人输入和产物放在已忽略的 `books/`、`out/` 目录中。
- 从旧版升级时，章节 ID 改由文档标题或文件名生成。Skill 与 CLI 现在共用标题和版权行过滤规则，旧计划建议重新生成并核对切片。旧对齐 JSON 可继续读取，缺少的分数类型记为 `unknown`，导出时会重新核对两本书。详情见[兼容说明](TECHNICAL.md)。

## 开发

```sh
uv sync --locked --group dev
uv run --locked --group dev python -m pytest tests skills/bookalign-labse/tests -q
uv run --locked python scripts/sync_skill_core.py --check
uv run --locked python -m bookalign.benchmark benchmarks/mini.json --engine length-rules
```

共享逻辑在 `bookalign/`，修改后用 `python scripts/sync_skill_core.py` 刷新 Skill 副本。提交前见 [AGENTS.md](AGENTS.md)。[评测说明](benchmarks/README.md) 记录了可复现实验、误修和未验证项。

## 友情链接与致谢

朋友的 [bilingual-epub-toolkit](https://github.com/StarryGuli/bilingual-epub-toolkit) 使用 Gale–Church 做低成本对齐，也提供在线服务。BookAlign 的 CPU 路线借鉴了它用长度证据和路径代价差判断疑点的思路。

感谢 [Flow](https://github.com/pacexy/flow) 提供阅读环境，[Vecalign](https://github.com/thompsonb/vecalign) 带来的算法启发，[Bertalign](https://github.com/bfsujason/bertalign) 提供的语义对齐实现，以及 [calibre](https://github.com/kovidgoyal/calibre) 提供的 EPUB CFI 实现参考。
