# 段落对齐评测

从仓库根目录运行。默认只用基础依赖。命令中的 `uv run` 可换成已激活的 Python 3.12 环境。

```sh
uv run python -m bookalign.benchmark benchmarks/mini.json --engine index
uv run python -m bookalign.benchmark benchmarks/mini.json --engine length
uv run python -m bookalign.benchmark benchmarks/mini.json --engine length-rules --stride 0
uv run python -m bookalign.benchmark benchmarks/mini.json --engine length-rules --output out/mini.json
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
- `--offset` 在 0 到 16 之间平移扰动位置，便于检查结果对位置的敏感程度。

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

指定 `--cache-dir` 即切换到 `cache_replay`。只有匹配到本地缓存、满足阈值的建议才参与内存中的模拟替换。缺少缓存时保留原路径。报告分别记录命中、修对、改错和最长漂移。两种模式都不发网络请求，也不写入对齐文件。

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
