# 给已有的双语配对做第二遍校对

`bookalign.proofread` 接收一份保存好的对齐 JSON。既可以来自 Bertalign ＋ LaBSE，也可以来自长度法、人工排版或其他工具。只要两侧单元还在，就能重新核对它们的对应关系。书里原本就没有抽取出来的内容，需要先回到选章和抽取阶段检查。

## 先看一个实际例子

在项目根目录执行以下命令，使用一个新的输出目录。装好基础依赖后可断网运行。

```sh
uv run --locked python -m benchmarks.proofread_eval --output out/proofread-demo
```

- 打开 `out/proofread-demo/labse/review.html`，选择「有分歧」。钟表铺那一段的原方案把三句译文放在了一句原文下面。切换到「模型备选（证据不足）」，最后一句会变成单独的增译。原始句级路径从 `1:3` 变成 `1:2 0:1`。
- 对照 `length/review.html`。同一故事交给轻量对齐器后，一处漏译和一处增译隔了十段。展开「双向核对」，查看两端怎样分五轮走回原来的边界。
- 再看 `length-drift/review.html` 的「章节与进度」。首章的第一批在结尾出现连续分歧，于是追加了 `[8, 16)`。第二章末尾 3 条配对没有入选。`labse-drift/review.html` 则是在不追加批次的情况下找到了增译备选。
- 打开 `clock-swapped/review.html`，展开「对照章节节选」。两章写的都是同一家店，译文却放反了。程序停在章级，提示应检查的邻章。没有逐段编辑窗口，未核对数仍然可见。

复现方法、误报和用量见[离线实验](../benchmarks/proofread_replay/README.md)。示例目录里的 `example-edits.json` 仅模拟在这些有参考答案的原创样本上人工确认。实际校对命令只产出报告和可选的本地页面。

## 选起点

有 BookAlign 的 `alignment.json` 时，先在本地看范围。下面两条命令均不请求模型。

```sh
uv run --locked python -m bookalign.proofread out/alignment.json --output out/all-plan.json
uv run --locked python -m bookalign.proofread out/alignment.json --focus --output out/focus-plan.json --html out/focus-plan.html
```

1. **先看选章。** 打开「章节与进度」。有大量单边空缺时，先核对源文件、版本和选章。`coverage.check_first` 最多列出 5 个应优先查看的区间，排序依次考虑暂停、单侧配对过半和单组超长。单侧数只是结构事实，不能直接判定漏译。
2. **选检查密度。** 默认检查范围内每个可处理组。`--focus` 复用本地规则，挑出单边、可疑拆合、低路径代价差附近的配对，对平稳部分每 32 组抽查至多 8 组。小于 6 组的平稳尾段可能完全跳过。隔离区间多时，抽检请求数也可能略升。对照计划再选。如果打算抽检后再决定是否全查，可改用下文的 `--follow-drift`。
3. **选范围。** 默认从首个未锁定配对开始，沿书序推进。`--pair-range 120 184` 只看从 0 开始的配对编号 120 到 183。一个配对可以包含多句甚至多段。范围端点会同时截断两边，尽量选完整的章、切片或两端都有可靠对应的区间。局部章级判断只代表这个区间。
4. **选粒度。** `--level paragraph` 为默认值。先将连续同段的句子合并，走到两边都完整结束的最早边界，才构成一个可检查组。`--level unit` 按输入的原始单元核对，适合细查句级错位、超长组和缺少可靠段落编号的旧数据。校对页编辑路径始终按原始单元计数。

一个区间在章节、任务、人工锁或用户指定的端点处结束。单个配对本身横跨多个章节时会标记 `cross_chapter`，其余部分继续处理。单边整章、保留附录和人工确认的内容不交给段落模型。`retained_source` 和 `retained_target` 统计的是配对以外的单元数。

## 从抽检追到错位边界

`--follow-drift` 可以单独使用。它先按全查的方式分批，再选择与风险区间相交的批次，以及每个平稳抽样区间中点所在的批次。它会核对选中批次里的**全部文字**，范围可能超出固定的 `--focus` 选区。要严格限制可发送内容，先用 `--pair-range` 限定配对范围。

如果一串连续低于阈值的配对中至少一组低于 0.5，并且一直延伸到抽检边缘，就向相应方向多检查一批。两侧都可追查，同一批只查一次。只扩展一轮，不跨越请求失败、人工锁、任务和章界。追加后仍没有可靠边界，就保留疑点等待人工判断。

以下命令可以直接使用上面的原创样本，不请求网络。

```sh
uv run --locked python -m bookalign.proofread out/proofread-demo/length/alignment.json --follow-drift --dm gemini-replay --cache-dir out/proofread-demo/cache --output out/drift.json --html out/drift.html
```

想补查其余批次时，删掉 `--follow-drift`，沿用初稿、配对范围、分组粒度、批大小、模型和缓存目录。已经完成的逐行请求可以复用。全查时疑点可能合并或变化，双向追问只复用问题完全相同的记录。`--focus` 保持原有固定选区，分批可能与全查不同。

本地预检只能列出首轮批次。取得模型判断后，`coverage.expanded_batches` 和 `expanded_pairs` 记录追加安排的批次与配对数，`chapters[].expanded` 给出区间。缺少回答的追加批次会同时计入未核对和未完成追问。抽检几乎覆盖全书时，直接全查更简单。

## 对照原书补查覆盖

如果初稿来自 BookAlign，且保留了制作时的两本 EPUB，建议在花费模型额度前做一次整书检查。即使只准备复核 `--pair-range` 指定的一小段，`--books` 也会在本机核对整份初稿、单侧配对和保留材料。

```sh
uv run --locked python -m bookalign.proofread out/alignment.json --books books/source.epub books/target.epub --dm off --scope chapters --output out/coverage-plan.json --html out/coverage-plan.html
```

遇到已有单元的内容或位置不符、重复、乱序时，程序会在请求模型前报错。若只有遗漏，会列出缺口，仍可继续校对已有配对。`coverage.missing_body_paragraphs` 分别统计原文、译文里未完整覆盖的正文段数。`inventory.source` 和 `inventory.target` 记录具体位置。

- `incomplete_body` 按文档及连续段落列出区间，`spine`、`start_para` 和 `end_para` 从 0 开始，**包含最后一段**。页面用从 1 开始的文档号和段号。
- `partial_paragraphs` 列出只覆盖了部分句子的段落。`inside_aligned_spines` 统计缺口中有多少段在已参加配对的文档里。这两种情况都要先回查抽取或切片。
- 整个文档没有参加配对时，先检查选章、版本和附文。如果本应对译，回到选章步骤。若已确认所有这些内容都应单独保留，可执行下列本地命令。

```sh
uv run --locked python -m bookalign.parallel retain-unmatched out/alignment.json --books books/source.epub books/target.epub --output out/retained.json
```

此命令只把未配对文档中缺失的完整正文段加入对应侧的保留清单，标记为 `unmatched_source_chapter` 或 `unmatched_target_chapter`。两侧都通过覆盖检查后才写入新文件。已有配对和人工锁保持原状。请保留旧文件，用 `out/retained.json` 重新生成校对页和补丁。清单覆盖完整只说明抽取出的正文有去处，无法证明选章和翻译对应正确。

## 显式启用模型

**以下 Gemini 命令会把选中的书稿片段发送到 Google，可能收费。** 先确认可外发的材料和限额。只查章节时，每区间每侧抽取开头、中间、末尾各 160 个字符，短于或等于 480 字符的一侧会完整发送。逐行和追问会发送选中单元的文字。HTML 含正文和章节节选，即使 `--dm off` 也要在本地妥善保管。

```sh
uv run --locked python -m bookalign.proofread out/alignment.json --scope chapters --dm gemini --env-file .env --cache-dir out/book-cache --max-requests 6 --output out/chapters.json --html out/chapters.html
```

核对章级结果后，可选择下列的一种方式。

- 从头到尾先过章节，再检查重点行。与上一步同范围、同问题的章节判断可复用。

```sh
uv run --locked python -m bookalign.proofread out/alignment.json --focus --dm gemini --env-file .env --cache-dir out/book-cache --max-requests 12 --output out/proof.json --html out/proof.html
```

- 已人工确认选章时，用 `--scope rows` 在已知的范围内直接查行。例如对前 8 个配对做完整检查。它会跳过章级拦截，不能用来解决选错章节的问题。

```sh
uv run --locked python -m bookalign.proofread out/alignment.json --scope rows --pair-range 0 8 --dm gemini --env-file .env --cache-dir out/book-cache --max-requests 4 --output out/proof.json --html out/proof.html
```

默认 `--dm off` 只列计划。`--dm gemini-replay` 只读 Google 缓存，`--dm replay` 只读 Jev 缓存，均不需要密钥。使用 Jev 实时判断需显式选择 `--dm jev` 并在环境中设置 `TYPESAFE_API_KEY`。`--env-file` 仅用于 Gemini 实时请求。两种后端使用同一套问题和本地校验，本次实测只覆盖 Gemini Decision 1。

**续查和预算。** 用同一初稿、参数和缓存目录重跑。章节判断、分批筛查和追问都绑定实际输入、问题、选项和模型，命中缓存不花本次额度。更换选区可能改变分批和命中。`--max-requests`、`--max-input-tokens`、`--max-usd` 按每次运行重新计算，跨次使用请先核对累计用量。按 Gemini 当前设置，每次发送前预留 262,144 个输入 Token，按每百万 0.10 美元计算约 0.0262 美元。把上限设为 0.01 美元会阻止首个请求。验证实际用量后才释放未用预留。详见[预算说明](decision-review.md#如何理解预算)和 [Google 价目表](https://aistudio.google.com/docs/pricing#gemini-decision)。

## 两边怎样往前走

1. **章级判断。** 默认 `--scope full` 先让模型判断两边抽样是否讲同一组具体事件。每批最多 4 组。达到默认 `--threshold 0.85` 记为 `agree`。其余若有相邻候选，会在当前译章、相邻译章和「无法判断」之间再选一次。若首轮极低、邻章或拒选获得强支持，或两次判断都指向其他译章，就暂停这一章。强支持原章可将初判的暂停降为存疑。邻章只供重划章节时参考，不能用段落补丁跨章搬动正文。
2. **查现有配对。** 每个完整组问一次是否语义对应，单边组问是否为合理增删。默认每批 8 组，`--batch-size` 可设 1～24。合并连续低于阈值的组，跨请求批次也会合并。仅当其中存在低于 0.5 的判断、两端都有已查边界或到达所选端点，才进一步寻找修法。漏掉的请求和未抽到的行都不能充当可靠边界。
3. **双向找译文。** 给原文、译文各一个游标，默认各向前看 4 个单元。一次请求中，每个单元独立选择对面的一项、相邻两项、确实缺失或无法判断。每一项都要以超过 0.5 的概率互相指向同一组，才接受这一小步。支持 `1:1`、`1:2`、`2:1`、`2:2`。前置空缺必须有随后的互相对应作证。尾部空缺必须已经接到正向配对、两侧都看到末尾且逐项明确选择缺失。
4. **保持进展。** 未到末尾时给下一轮留出上下文。卡住时至多再看一次，扩大到最多 8 项，或在已有完整范围内把编号改为具体文字再问。`--lookahead` 控制初始前瞻，取值 2～8。仍冲突、两边都选缺失、区间孤立或预算用尽则保留原方案。单个问题放不下会标出范围，不用残缺正文代替整段。
5. **接回两端。** 候选必须完整走到原范围结束的位置。两边都走完后，才换回最初的句子或段落计数。未变动段内沿用原路径。每一项选择都过阈值、章节无待定且有实际变化才显示为建议。较弱的完整路径只供比较。概率未经小说人工标注校准，不能当成自动接受的错误率保证。

这套做法参考了 [Jev Cookbook 的并行提问与分流](https://datawhalechina.github.io/jev-cookbook/course/04/)、[分层判断](https://docs.typesafe.ai/cookbooks/hierarchical_classification)、[按行恢复结构](https://docs.typesafe.ai/cookbooks/autoformat)和[对候选配对分流](https://docs.typesafe.ai/cookbooks/entity_alignment)。BookAlign 自己维护双端游标、锁和覆盖，模型只回答有限选项。

## 看进度，确认后再重建

报告不写正文。`coverage.screened_pairs` 统计已有逐行判断的原配对，包括仍有疑点的行。`locked_pairs`、`screened_pairs` 与 `unchecked_pairs` 合计等于所选范围的配对数。`not_selected_pairs` 是未核对数的子集。`first_unchecked_pair` 给出首个未核对编号。`unanswered_followups` 单独统计缺失的追问，逐行查完也可能仍有未完成的追问。`requests`、各章 `checks` 和窗口 `trace` 可以按请求号互相核对。`trace` 中的 `s1` 和 `t1` 每轮都从可见范围的第一项重新编号。

打开 HTML，先看章节面板和「有分歧」，再检查其余疑点。逐项比较原方案、建议或备选，确认后导出补丁。模型本身不会确认任何行。以下命令假定已将导出的文件存为 `out/edits.json`，初稿来自这两本原始 EPUB。

```sh
uv run --locked python -m bookalign.corrections out/alignment.json out/edits.json --output out/reviewed.json
uv run --locked bookalign source.epub target.epub out/reviewed.epub --alignment-json-input out/reviewed.json --report-json out/reviewed-checks.json
```

输入文件的字节指纹、区间、原路径和两端覆盖都要吻合。相邻编辑不能重叠，不能跨章、跨任务或覆盖锁定区。新结果会锁定已确认内容，拆合后行号可能变化，下次复查请使用新文件重新取范围。人工确认补丁和原始 JSON 可以一起留存用于撤销。

## 导入其他工具的结果

`bookalign.parallel` 把其他来源整理成相同的对齐 JSON。输入输出路径需要分开，目标文件须为新文件。尽量保留原始分段。以下 JSONL 每行一个对象，章节标签变化就切换章节。

```jsonl
{"chapter":"开场","source":["One.","Two."],"target":"一，二。"}
{"chapter":"开场","source":null,"target":"译注。"}
{"chapter":"开场","source":"Done.","target":"完。","locked":true}
```

- `source` 和 `target` 必填，可用字符串或有序字符串数组，`null`、空串和空数组表示该侧没有内容。两边不能同时为空。`chapter` 可用字符串或整数，请在同章每行重复填写，默认全书同章。可选 `job_id` 划分任务，`locked` 标识人工锁定。外部打分不作判断依据。
- TSV 用 UTF-8、无标题行、两列，空白行分章。单边留空就表示该侧缺失。含制表符或换行的单元格用双引号包围。导出 TSV 会把同侧多项合成一个带换行的单元格，不能保留拆分信息和人工锁。要继续校对请保留 JSON，跨工具交换优先用 JSONL。
- EPUB 默认只接受明确标记的 `simple` 配对。旧版已经合并显示的多句只能作为一个可见单元读回。新版通过行内标签保留单元边界。若已确认正文严格按原文、译文交替，可显式指定 `--epub-layout alternating`，只接受正文直接子段落和配对后的空行，可有一个开头的 `h1` 标题。不识别的结构、未配对段和附录会中止导入。交替方式无法自行判断偶数次删增或译文放反的情况。优先使用制作成书时的对齐文件。

```sh
uv run --locked python -m bookalign.parallel import pairs.jsonl --source-lang en --target-lang zh --output out/external.json
uv run --locked python -m bookalign.proofread out/external.json --output out/external-plan.json
```

人工校对和补丁应用步骤与上文相同。外部文本没有原 EPUB 的段落定位与排版。拿到校正后的 `out/external-reviewed.json` 后，可导出文本配对或新建纯文字双语 EPUB。

```sh
uv run --locked python -m bookalign.parallel export out/external-reviewed.json --output out/pairs.jsonl
uv run --locked python -m bookalign.parallel export out/external-reviewed.json --output out/pairs.epub
```

文本导出会按顺序重新编号章节，跳转、版式、定位、分数和原书元数据仍应以原文件为准。若原 JSON 还有配对之外的保留材料，文本导出会提示改用带附录的 EPUB，避免遗漏。
