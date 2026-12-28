# 在本地重放 Gemini Decision 1 的判断

这组记录回答两个问题。DM 能否找出规则留下的等长错位？合批到底节省了什么？

## 先看结果

使用 [12 个原创英中、日中片段](../decision_cases.json)，6 个配对正确，6 个有错。每个片段有一个预设初稿和参考答案，包括译注、合法删节、对白、拆段、合段和等长错位。先前的提示词试验使用 [mini](../mini.json)，这次固定问法和阈值后才看新片段。这里专门测试复核，初稿由人工构造，不能据此推断整书错误率或规则的召回率。

**只想给 Agent 排查错位时，先试 `audit`。** 每批 4 窗，3 次请求共 2,303 个输入 Token。按模型对当前配对的同意概率从低到高排序，前 6 项恰好都是错位。按事先选定的 0.5 界线追问时，6 个错位和 3 个正确片段入选。错位组的最高同意概率与正确组的最低同意概率仅差约 0.003，不能照着这个差距调阈值。

| 问法 | 每批筛查窗口 | 每批追问窗口 | 请求 | 问题 | 输入 Token | 高置信改动建议 | 仅供比较的备选 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 只筛查 `audit` | 4 | — | 3 | 12 | 2,303 | — | — |
| 只筛查 `audit` | 1 | — | 12 | 12 | 2,699 | — | — |
| 全部逐段选编号 `links` | — | — | 12 | 73 | 11,238 | 1 | — |
| 筛查后追问 `cascade` | 1 | 1 | 19 | 54 | 11,612 | 1 | 4 |
| 筛查后追问 `cascade` | 4 | 1 | 12 | 65 | 13,433 | 1 | 4 |
| 筛查后追问 `cascade` | 4 | 4 | 6 | 65 | 13,434 | 0 | 6 |

表内为每个方案在无缓存时需要的请求和 Token，复用相同问题时按记录用量还原，不可相加作为实际账单。`links` 只给出编号，`cascade` 追问把译文写进选项，后者单题更长。所有列出的建议和备选都吻合参考答案。单窗追问未能为 en-port 给出可用排法。最后一行减少了请求次数，Token 几乎不变，模型也更犹豫。没有足够证据认定合批通常更准或更便宜。

默认 `--threshold 0.85`。4 窗合批筛查只有 1 个错位达到强烈反对的标准，其他 11 个保留待审。`agreement_brier` 取同意概率与原路径正确标签（0 或 1）之差的平方均值，越低越好。合批为 0.1412，逐窗为 0.1051。这里的样本量小且刻意均衡，未验证模型概率在小说读者实际遇到的疑点上是否可靠。

## 零联网复现

本目录只收录**最后一行**的 6 个应答，包含模型版本、请求指纹、选项编号、概率与用量。由 [评测脚本](../decision_eval.py) 在本地生成初稿，参考答案不会进入请求。以下命令从仓库根目录运行，首次准备请用新的输出文件。后续可重复运行后三条命令。

```sh
uv run --locked python -m benchmarks.decision_eval out/dm/fixture.json
uv run --locked python -m bookalign.review out/dm/fixture.json --output out/dm/report.json --html out/dm/review.html --mode cascade --followup-batch-size 4 --dm gemini-replay --cache-dir benchmarks/gemini_replay
uv run --locked python -m benchmarks.decision_eval out/dm/fixture.json --report out/dm/report.json
uv run --locked python skills/bookalign-labse/scripts/inspect_review.py out/dm/fixture.json out/dm/report.json --flags-only --max-chars 0 --limit 3
```

打开 `out/dm/review.html`，在「有分歧」中选择「模型备选（证据不足）」。6 条备选都经过顺序和覆盖检查，均未达到建议阈值。若人工逐一核对后全部采纳，可修复 14 个原文单元、14 个译文单元的错配，参考答案下新增错配为 0。程序没有自动采纳任何改动。

- 正常回放时 `cache_hits=6`、`replayed_input_tokens=13434`、`requests=0`、`estimated_usd=0`。按 [Google 付费标准价](https://aistudio.google.com/docs/pricing#gemini-decision)，无缓存估算约 0.0013434 美元。实际费用取决于账号和当时价格。
- 单独检查筛查结果，可以改成 `--mode audit` 并去掉 `--followup-batch-size 4`。同一批次的 3 条筛查应答会命中缓存。将最后一行中的 `--flags-only` 改成 `--below-agreement 0.5` 可以查看 9 个可能需要追问的片段。
- 改变提示词、输入、选项、批次或模型会改变缓存键。缓存缺失仍保持离线。调整阈值可以复用同一组判断。新实验请用独立的缓存目录。远程选项和预算见[决策复核说明](../../docs/decision-review.md)。
