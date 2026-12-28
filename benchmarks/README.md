# 段落对齐评测

从仓库根目录运行。默认只用基础依赖。命令中的 `uv run` 可换成已激活的 Python 3.12 环境。

要模拟对齐前的跨文件选章，可[离线检查两个接缝](../docs/structure-diagnostics.md#离线体验一次-dm-复核)。[原创小样](structure_demo.py)把真实续文和无关插页放在相似的位置。[重放记录](structure_replay/)只含版本、请求指纹、选项概率与用量。

想先试决策模型，可[离线重放 Gemini Decision 1 实测](gemini_replay/README.md)。12 个原创片段含 6 个已知错位。单独筛查、逐段提问和筛查后追问有不同的请求数、Token 用量和拒答情况。

```sh
uv run python -m bookalign.benchmark benchmarks/mini.json --engine index
uv run python -m bookalign.benchmark benchmarks/mini.json --engine length
uv run python -m bookalign.benchmark benchmarks/mini.json --engine length-rules --stride 0
uv run python -m bookalign.benchmark benchmarks/mini.json --engine length-rules --output out/mini.json
uv run python -m bookalign.benchmark benchmarks/mini.json --engine length-anchors --output out/anchors.json
```

[mini.json](mini.json) 包含 12 个原创的英中、日中短例，覆盖增删、拆合、对白和两侧段落数相同的连续错位。样本用于调试，不能据此估计真实书籍的准确率。默认每 32 步在平稳区抽检最多 8 步。`--stride 0` 关闭抽检。疑点窗口互不重叠，每窗默认给出 5 条候选路径，含当前路径。用 `--candidates 2` 至 `12` 改数量，用 `--cost-only` 关闭额外的单边增删候选。

## 录入自己的案例

每个案例填写唯一 `id`、类别 `category`、原文 `language`、译文 `target_language`（默认 `zh`）、两侧文本和可接受的完整路径。下例两条原文合在一起被翻译，译本最后多了一段附言。

```json
{
  "version": 1,
  "cases": [{
    "id": "my-01",
    "category": "join-and-add",
    "language": "en",
    "source": ["The ferry left.", "It was raining."],
    "target": ["渡轮在雨中离港了。", "译注：航线后来停运。"],
    "gold": ["2:1 0:1"]
  }]
}
```

每一步的两个数依次表示消耗的原文、译文段数。两侧都从头开始、按序前进，必须刚好用完整个样本。允许列出多条完整路径。评分选择双侧错配之和最小的一条，禁止拼凑多个答案的局部结果。

`source` 或 `target` 也可以引用固定抽取结果，路径相对于评测文件。段号从 0 开始，两端均包含，按抽取结果中原始 `paragraph_idx` 过滤，只选择 `alignment_role=align` 的段落。请将含正文的私有测试放在忽略目录 `out/` 下。

```json
{"extraction": "source_extraction.json", "chapter_id": "chapter-1", "start_para": 2, "end_para": 12}
```

已有算法可通过 `--predictions out/paths.json` 参与同一评测，文件是从样本 ID 到路径字符串的 JSON 对象，例如 `{"my-01":"1:1 1:1"}`。也可用本机已有 LaBSE 权重在相同段落上运行 Bertalign。此对照的输入粒度是段落，不能代表原有句级生产流程的效果。

```sh
uv run --group align python -m bookalign.benchmark benchmarks/mini.json --engine bertalign --model-path /path/to/LaBSE --device cpu
```

## 新增的双向校对与 LaBSE 对照

[离线重放](proofread_replay/README.md)用两份对齐器的实际初稿，比较章级判断、连续错位的恢复、待查量和 Token 成本。运行 `uv run --locked python -m benchmarks.proofread_eval --output out/proofread-demo`，无需模型和密钥。

以下是同一次开发验证中另做的**同粒度初稿对照**，未经过 DM 校对。对两种算法直接输入同一组段落，以每段对应的另一侧单元集合是否吻合计算错误。每个格子分别列出原文和译文段数。

| 样本 | 总段数 | `length-anchors` 错配 | Bertalign ＋ LaBSE 错配 |
| --- | ---: | ---: | ---: |
| `mini.json` | 56 / 57 | 6 / 6 | 1 / 1 |
| `decision_cases.json` | 61 / 59 | 9 / 9 | 1 / 1 |
| `proofread_cases.json` | 27 / 27 | 14 / 14 | 1 / 1 |

用上文的 `--engine bertalign` 命令换入相应文件即可重测。这里 `decision_cases.json` 用两种算法现算，复核试验用的是该文件中预先指定的初稿。两项实验的问题不同。自写例子刻意包含错位、增删与拆合，不能外推成真实整书的错误率。

## 如何读报告

- 对每段比较另一侧所有对应段号组成的集合，空集合代表该段确实没有对应内容。两侧单独计错，连续错位取最长的一段。定位坐标从 0 开始，窗口区间为左闭右开。
- `source_errors_in_windows` 表示原文错配中被规则或抽检选中的段数。窗口内要改对全部对应关系，必须同时满足两侧边界。
- `source_errors_with_valid_option` 表示完整候选路径中存在正确选项的窗口覆盖了多少错段。`source_errors_with_valid_links` 表示逐段选择附近译文范围再拼回单调路径时，理论上能覆盖多少错段。这两项只衡量候选的表达能力。任何模型实测结果都应另列。
- `elapsed_seconds` 包括对齐、生成窗口、验证候选及评分，排除读入样本。逐样本报告记录路径和计数，不写入书籍正文。

## 用历史示例做受控扰动

```sh
uv run python -m benchmarks.replay_examples --output out/legacy.json
uv run python -m benchmarks.replay_examples --offset 13 --output out/legacy-shifted.json
```

脚本本地读取仓库已有的两本双语 EPUB，只认同级的原文段、中文段、空行三元组，去除 ruby 读音并通过字符集筛选。每个至少含 16 组的文档独立运行。仅保留识别出的行，混合语种、漏配以及其他版式会被跳过。报告只含文件指纹、计数和耗时。

- `unchanged` 以旧版相邻行作为一一对应的参照，按下标配对天然全对。
- `shift` 每 48 组删掉一段译文，在六组后加入一段原创插文，保证两侧总数不变。
- `join` 每 48 组分别合并一次译文、一次原文，保留已知的新旧坐标。
- `mixed` 保留首尾，在中间逐步抽取单边缺失（每侧 2%）、相邻两段合并（每侧 3%）或原配对。允许相邻操作连续发生，两侧总数可不同。
- `--offset` 在 0 到 16 之间平移固定扰动位置，在 `mixed` 中与文档序号一起作为可复现的随机种子。

历史输出本身可能有错。该实验衡量对旧版排版的复现和对已知结构变化的恢复能力。开发集与留出集仍需按作品划分，独立标注语义关系。

## 不上传也可以测复核上限

```sh
uv run python -m benchmarks.review_budget --suite benchmarks/mini.json --caps 0 1 3 5 6
uv run python -m benchmarks.review_budget --example en --scenario shift --output out/en-curve.json
uv run python -m benchmarks.review_budget --example ja --scenario shift --output out/ja-curve.json
uv run python -m benchmarks.review_budget --example ja --scenario shift --offset 13 --shuffle-seed 42
uv run python -m benchmarks.review_budget --suite benchmarks/mini.json --cache-dir out/decision-cache --caps 0 3 6
```

`oracle_reachable` 模式按实际复核顺序选窗。假设有正确选项就一定能选中，没有就保持原样。整章先固定一条最接近初始路径的参考答案，生成窗口和排序看不到答案。`--mode paths` 对比整条路径的可达性。`--shuffle-seed` 打乱同一批候选窗口以检查排序收益。`--max-bytes` 限制累积的请求 JSON 字节数，便于比较发送量。字节数不能换算成实际费用。

指定 `--cache-dir` 即切换到 `cache_replay`。默认按 Jev 的格式查找，Gemini 缓存加 `--backend gemini`。只有匹配到本地缓存、满足阈值的建议才参与内存中的模拟替换。缺少缓存时保留原路径。报告分别记录命中、修对、改错和最长漂移。两种模式都不发网络请求，也不写入对齐文件。

### 2026-12-28 开发记录

12 个合成案例共 56 段原文，按序配对、纯长度、长度加规则分别有 28、18、11 段错配。后者的 6 个窗口中，最多 5 条完整候选路径只能覆盖其中 2 段的正确答案，逐段选择可表达全部 11 段。关闭独立抽检会漏掉一处连续 6 段的等长错位。

下表采用历史示例的 `shift` 测试和默认位置，列出**理想选择下剩余原文错配数**。实际可选窗口数按原文段数向下折算。此处只限制窗口数，未限制 Token 或费用。未调用 DM，未测得模型准确率。

| 每 5,000 段窗口上限 | 英中选窗数 | 英中剩余 / 2,619 | 日中选窗数 | 日中剩余 / 1,452 |
| ---: | ---: | ---: | ---: | ---: |
| 0 | 0 | 218 | 0 | 74 |
| 50 | 26 | 195 | 14 | 47 |
| 125 | 65 | 132 | 36 | 24 |
| 250 | 130 | 32 | 72 | 1 |

在最后一行预算下，把扰动平移 13 段后，英中和日中分别剩 55、29 段，说明结果对位置敏感。旧的 8 步上限会切断部分可修窗口。将疑点窗口扩大到 12 步后，按原 8 步方案的请求字节总量封顶（英中 827,908 字节、日中 489,723 字节），默认位置剩余错配分别从 102 降到 87、从 22 降到 12。不能把这组开发数据外推到新作品。

### 共有词和汉字的效果

`length-anchors` 在 `length-rules` 上加入可选的[低频词与汉字证据](../bookalign/align/anchors.py)。在章内按出现段数降权，每侧最多出现 6 段。仅保留两侧互为唯一最佳且靠近对角线的候选。线索只影响路径代价，不锁死匹配。无共同字符的书不容易获益。

下表是实际的本地程序输出，全部为 **0 次 DM 请求**。日中、英中历史回放使用 `--offset 0`。德法使用原有 Text+Berg 句级标注，分母去掉 4 个无标注原文句。

| 样本 | 原文数 | 纯长度错配 | 加规则 | 加规则和锚点 |
| --- | ---: | ---: | ---: | ---: |
| 原创短例 | 56 | 18 | 11 | 6 |
| 日中原排版 | 1,452 | 7 | 7 | 5 |
| 日中等量删增 | 1,452 | 74 | 74 | 34 |
| 日中拆合 | 1,424 | 11 | 11 | 11 |
| 英中等量删增 | 2,619 | 235 | 218 | 218 |
| 德法句级标注 | 987 | 227 | 194 | 183 |

日中等量删增的净改善 40 段，包含修对 47 段、改错 7 段。固定参数后平移 3、7、16 段，错配分别从 91、73、65 降到 43、39、41。同位置的日中拆合分别从 9、10、9 变为 12、9、7。英中三种场景在这些位置均未受锚点影响。它们是同两部作品上的位置复测，尚无独立留出书籍。可用 `--engine length-anchors` 重新跑预算曲线。

### 同一批疑点要发多少请求

```sh
uv run python -m benchmarks.review_budget --example ja --mode links --caps 20 1000
uv run python -m benchmarks.review_budget --example ja --mode audit --audit-batch-size 1 --caps 20 1000
uv run python -m benchmarks.review_budget --example ja --mode audit --audit-batch-size 4 --caps 20 1000
```

将 `ja` 替换为 `en` 可复测英中。下表基于 `length-rules`、`shift`、偏移 0 的完整队列。本地序列化各模式实际会提交的 JSON，0 次外部请求。批次最多 4 窗并受 24,000 字节限制。

| 任务 | 日中请求数 | 日中问题数 | 日中总字节 | 英中请求数 | 英中问题数 | 英中总字节 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 逐段选范围 `links` | 75 | 800 | 705,112 | 168 | 1,660 | 1,413,188 |
| 整窗选路径 `paths` | 75 | 150 | 498,012 | 168 | 336 | 991,800 |
| 单窗判断 `audit` | 75 | 75 | 447,658 | 168 | 168 | 887,195 |
| 多窗判断 `audit` | 23 | 75 | 445,266 | 47 | 168 | 881,629 |

这批窗口包含日中 74 个错段中的 73 个，英中 218 个中的 202 个。筛查模式只问当前配对是否成立。合并请求主要减少往返次数，减少问题才明显降低上传量。字节数、请求数均不能代替计费 Token，也不能推断哪种模式的判断更准。

只运行 `audit` 规划时，`source_errors_seen` 只数请求覆盖到的原始错段，所有窗口都算未答。加 `--cache-dir` 时，`audit_counts` 交叉统计 `flag`、`review`、`agree` 和参考路径判定的 `wrong`、`correct`。尤其要看 `agree_wrong`（漏报）和 `flag_correct`（误报）。缓存未命中单列为 `unanswered_windows`。

### 德法句级交叉检查

```sh
uv run python -m benchmarks.textberg
uv run --with numpy python -m benchmarks.textberg --vendor-f1 --output out/textberg.json
```

使用[仓库内 Bertalign 附带的 Text+Berg](../bookalign/vendor/bertalign/README.md#batch-processing--evaluation) 7 份德法文本和配对标注，保留非连续关系及重复索引的对应并集。空对应表示显式删增，未标元素单列。可选的原版评分脚本还会按整组配对计分。三种方案的严格 F1 依次为 0.756、0.789、0.793，最长原文错位为 30、22、22 句。该语料已用于规则开发。测试目录不打入 wheel。
