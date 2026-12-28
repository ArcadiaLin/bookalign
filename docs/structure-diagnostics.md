# 对齐前先查章节与注释

一本书可能把第三章拆成两份文件。按文件顺序硬配，第四章就会对到第三章的后半，注解又会对到第四章。即使两边每个段落都选上了，这条错位也能贯穿全书。

`bookalign.plan` 可以先检查两本 EPUB 和选章计划。默认离线运行，不加载嵌入模型，不改原书。诊断是可选的，省略两个报告参数仍会得到原格式的计划。

## 生成计划和报告

```sh
uv run --locked python -m bookalign.plan books/source.epub books/target.epub --source-lang ja --target-lang zh --output out/slices.json --diagnostics out/structure.json --html out/structure.html
```

打开 `structure.html`。先看「优先检查」，再看「待核对」。点击任务编号可跳到选章计划。页面含本地片段，按私有书稿保管。只要统计和定位时，省略 `--html`。需要逐段查阅时再加 `--extract-dir out/extracts`，完整抽取包含正文。

| 报告里的线索 | 在计划里怎么查 |
| --- | --- |
| 章号冲突、整本切分悬殊 | 先看卷、目录和相邻章题。核对前一章有没有跨文件，再调整后续配对。 |
| 一章跨文件 | 并排读接缝前后的两组段落。比如原文段号 219 开始续到第二份译文，前一项写 `end_para: 218`，后一项写 `start_para: 219`。 |
| 一个文件里有多个章题 | 对照第二个章题的位置，把同一文件分成连续切片。先排除目录。 |
| 未选正文或附文 | 补齐正文。确认译者序、后记等仅一侧有时，在原位置添加单侧任务及 `retain_reason`。 |
| 注解混入正文、注号断链 | 检查释文归属、注释容器和相对链接。不要因一个段落带注号就把整段正文排除。 |
| 印刷注号疑似脱落 | 对照高亮词形、假名读音和相邻注号。确认后在[阅读版计划](reading-edition.md)中显式加 `--restore-printed-notes`，只在排版副本中补引用。 |
| 跳号、篇幅异常 | 查看章首、章末和中段。合章、分段习惯、增删和版本差异都有可能，不能据此直接断定漏译。 |

S、T 分别表示原文和译文。文件号对应 EPUB 书脊下标，可能跳号。文件号和段号从 0 开始，段落范围包含两端，任务序号从 1 开始。切片使用计划里的 `chapter_id`，不要用书脊下标替换它。

## 按连续章号重建工作本

EPUB 内部的文件可以按大小切分。假如第一份文件有两章半，第二份只有一行诗，第三份接着第三章，先沿着章题把第三章拼完整，再对齐段落。两书章号齐全、文件边界很不一致时可用这个离线入口。

```sh
uv run --locked python -m bookalign.rechapter books/source.epub books/target.epub --source-lang es --target-lang zh --output-dir out/working
uv run --locked python -m bookalign.plan out/working/source.epub out/working/target.epub --source-lang es --target-lang zh --granularity paragraph --check-plan out/working/slices.json --diagnostics out/check.json --html out/check.html
```

选择一个新目录。原书保持原样。新目录里的四个文件一起保管。

| 文件 | 用途 |
| --- | --- |
| `source.epub`、`target.epub` | 按章组织的工作本。边界已合适的一侧直接复制。 |
| `chapters.json` | 两对文件的指纹、各卷章数和回查表。`working_spine` 对应工作本的书脊下标，`original_ranges` 按顺序列出原书的 `[书脊下标, 起段, 止段]`，从 0 开始，含两端。卷号、章号为 0 表示单侧保留。 |
| `slices.json` | 绑定工作本的段落计划。章题参加对齐，识别出的注解和图说单独保留。 |

先看 `out/check.html`，对读卷首、跨文件接缝和末章。确认后运行下列命令。后续校订、重建和制作阅读版都要沿用这对工作本。原书的旧坐标不能直接套用。

```sh
uv run --locked bookalign out/working/source.epub out/working/target.epub out/draft.epub --source-lang es --target-lang zh --aligner length-rules --slice-plan-json out/working/slices.json --alignment-json-output out/alignment.json
```

适用条件与限制

- 支持独立的「第三章」以及 `Chapter 3`、`Capítulo III. …` 等章题。两侧至少各两章，每卷从 1 连续递增，重启位置必须相同。混排文件中章号重启前还须有明确的卷末标志，如独占一段的 `Fin` 或 `Finis`。
- 需要重新分章的一侧限于结构简单的流式图文。程序重新生成样式与目录，支持 JPEG 和 PNG。碰到原书跳转链接、注解、独立图片页或无法归属的文字等情况会停下。无需重排的一侧可保留复杂排版与注释。
- 工作本会重新抽取，核对段落文字、顺序、章节边界和两侧覆盖。章号相同仍可能有版本差异。无章号、混入目录、边界不明或两侧分卷不同，回到原书用手工切片。核对底本后，确实只在一侧出现的段落可以单列并加[编校记](reading-edition.md#章题诗行和编校记)。

## 复查手工改动

保留计划中的两个版本指纹。编辑一份副本并使用新的报告文件名。

```sh
uv run --locked python -m bookalign.plan books/source.epub books/target.epub --source-lang ja --target-lang zh --check-plan out/edited-slices.json --diagnostics out/recheck.json --html out/recheck.html
```

复查只读计划。程序重新检查实际 `jobs`，忽略旧的 `flags`、`body_paragraphs` 和 `unmatched` 提示。版本指纹不符、重叠、倒序或空切片会报错。整份空任务清单可以诊断，不能直接用来出书。

- `coverage.complete` 表示抽取到的正文都有去向，包括单侧保留。检查 `notes`、`findings` 和双侧任务数量，再决定是否开始对齐。
- `findings` 给出优先级、任务序号、两侧位置和证据。位置依次表示 `[文件]`、`[文件, 段]` 或 `[文件, 起段, 止段]`。JSON 省去书名、路径、正文、章节 ID 和自定义任务名。
- `notes` 仅覆盖能识别的显式注释与星号注解。普通网页链接、其他符号和藏在图片里的注释仍需核对。容错解析会单独提示，严格排版仍需修复源 XML。
- `planned_questions` 和 `planned_requests` 是冷缓存时的候选问题数和合批次数。实际请求、缓存和本次费用估算见 `usage`。复核结果只作参考，不会改动任务或批准切点。

确认后按 [README 的选章流程](../README.md#2-章节对应有问题时先改计划)把修订后的计划交给 `--slice-plan-json`。已有对齐结果的章内错位可交给[双队列校对](proofreading.md)。

## 离线体验一次 DM 复核

以下两条命令用原创英中小样和仓库里的 Gemini 应答，无需密钥。

```sh
uv run --locked python -m benchmarks.structure_demo out/structure-demo
uv run --locked python -m bookalign.plan out/structure-demo/source.epub out/structure-demo/target.epub --source-lang en --target-lang zh --output out/structure-demo/slices.json --diagnostics out/structure-demo/report.json --html out/structure-demo/report.html --dm gemini-replay --cache-dir benchmarks/structure_replay
```

两处接缝都有连续的一对一长度配对，附近都缺少双向词汇匹配。第一处是猫头鹰故事的下半段，第二处把烛光下的故事接到了海图说明。一次请求共 385 个输入 Token，第一处模型给出 96.1% 的吻合概率，第二处给出 98.7% 的冲突概率。重放时应看到 `cache_hits=1`、`requests=0`。两题仅演示流程，概率未经整书校准。

[人工核对后的小样计划](../benchmarks/structure_reviewed.json)把第一章的两份译文分别接到段号 0–3 和 4–6。第二章只配对前三段正文，后三段缺译，海图说明也单侧保留。可以复查这份计划并直接制作 EPUB。

```sh
uv run --locked python -m bookalign.plan out/structure-demo/source.epub out/structure-demo/target.epub --source-lang en --target-lang zh --check-plan benchmarks/structure_reviewed.json --diagnostics out/structure-demo/rechecked.json --html out/structure-demo/rechecked.html
uv run --locked bookalign out/structure-demo/source.epub out/structure-demo/target.epub out/structure-demo/reviewed.epub --source-lang en --target-lang zh --slice-plan-json benchmarks/structure_reviewed.json --aligner length-rules --report-json out/structure-demo/build.json
```

复查应得到 `complete=true`、`planned_questions=0`。保留缺译和插页的决定来自人工核对。两个片段的模型判断不足以决定整章怎么处理。

## 控制外发范围

只在两类位置考虑 DM。第一类是能给出具体切点、局部词汇证据不足、中间文件还没安排的接缝。第二类是与本书其他双侧任务相比篇幅比例异常的切片。整本切分悬殊时先处理章节结构。已明确的章号冲突、注释问题、一般的段数差异都交给本地检查。

若已获准外发，在生成或复查报告时显式指定 `--dm gemini --env-file .env` 或 `--dm jev`，并设置本次预算。每题最多发送原译文各两处、每处 96 个字符的片段，每批最多 4 题。建议先离线查看 `decision.samples` 的位置。预算不足、缓存未命中、服务异常或模型拒答时，待查项仍保留。预留上限、费用口径及密钥用法见[决策复核说明](decision-review.md)。
