# 小窗口决策复核

对齐来源不同、疑似选错章，或错位跨越许多连续窗口时，可用[双队列校对](proofreading.md)。下文的 `review` 按固定小窗口工作，适合先用少量请求定位分歧。

适合已有 `alignment.json` 的读者。原有 Bertalign 结果、CPU 段落结果都能用。程序只写建议，保留输入原样。先看本地规划。

```sh
uv run python -m bookalign.review out/alignment.json --output out/review.json
```

## 本地校对与撤销

先用 `uv run python -m benchmarks.demo` 生成四章原创日中小样。打开 `out/bookalign-demo/review.html`，第一处有一行原文没有翻译，译本稍后又加了一行。可以自己拆合，也可以把同目录下的 `example-edits.json` 拖到页面上查看示例答案。该示例来自手写标注，未调用 DM。可对照初稿 `draft.epub`、校订版 `reviewed.epub` 和检查结果 `checks.json`。重新演示请用 `--output` 指定另一个空目录。

给自己的书生成页面时加上 `--html`。页面含所选片段，只需本地浏览器，无需启动服务。不要把 HTML 作为无正文报告分享。

```sh
uv run python -m bookalign.review out/alignment.json --output out/review.json --html out/review.html
uv run python -m bookalign.corrections out/alignment.json out/edits.json --output out/reviewed.json
uv run bookalign books/source.epub books/target.epub out/reviewed.epub --alignment-json-input out/reviewed.json
```

1. 从清单选择窗口，查看原方案、候选及可用的模型建议。左右方向键切换窗口。橙线标记与原方案不同的行。
2. 点击「手工调整」，用行内减号拆开配对，行间加号合并相邻行。也可直接输入路径，例如 `1:1 1:0 1:1 0:1` 分别表示正常配对、仅原文、正常配对、仅译文。路径必须按顺序用完窗口内的两侧内容。
3. 逐窗确认，或保留原方案。未确认的试改不会导出。用「撤销」回退最近的确认或导入操作。页面不使用持久化存储，关闭前请导出补丁，保存为命令中的 `out/edits.json` 或替换成实际下载路径。
4. 运行第二条命令写出新对齐文件，再用第三条命令重建 EPUB。补丁绑定原始 JSON 的字节指纹和窗口位置。改过正文、换了版本、重复编辑或覆盖不完整都会被拒绝。确认过的配对记为 `locked`，后续生成清单会跳过。要撤销已应用的修改，从备份的原始对齐文件重新应用所需补丁即可。

发现连续错位跨越多个窗口时，可以在第一条命令后加 `--pair-range 2 21`，单独校对全书第 3 至第 21 个配对。区间与报告中的 `pairs` 相同，从 0 开始计数，不含终点。把鼠标停在校对页的窗口位置上可以查看参数。最多选 32 个配对，不能跨章节、切片或包括已锁定内容。应用补丁后，后面的配对编号可能变化，请从新文件重新取区间。

独立 Skill 可直接运行 `python skills/bookalign-labse/review.py` 并传入相同参数。环境变量中即使已有密钥，默认也不发请求。报告只含区间、路径、判断依据、概率、统计和输入指纹。原始对齐 JSON、抽取文件和可视化预览含正文，请留在本地。

## 哪些段落需要检查

- 各章、切片任务和人工锁定区分别处理。单边缺失、代价差小、可疑拆合会触发复核。相邻范围先合并，疑点窗口最多 12 个对齐步骤，抽检窗口最多 8 步。已被规则明确识别的译注可以跳过。
- 默认每 32 步从未命中规则的部分抽查一小段，捕捉等长错位。`--stride 0` 可关闭。队列按风险排序，每 3 个风险窗口穿插 1 个抽检窗口，按全书分布安排抽检。单边空窗和超大分组没有可选路径，交给人工。
- `planned_requests`、`planned_questions` 和 `planned_request_bytes` 是打包后、查缓存及执行预算前的请求数、问题数和请求体总字节数，包含过大的单窗。实际调用和输入 Token 见 `usage`。报告按阅读顺序列出窗口，`rank` 为处理次序，`request` 为计划中的请求编号，`pairs` 为全书配对索引，0 起算、左闭右开。`source` 和 `target` 的坐标相对于当前章或切片内的输入序列。
- `path_margin` 是搜索带内排除当前一步时的最小额外代价。Bertalign 的固定分数标为 `placeholder`，旧 JSON 默认 `unknown`，后二者不触发低代价差判断。

## 选择后端和预算

| 参数 | 数据流向 | 缺结果时 |
| --- | --- | --- |
| `--dm off`（默认） | 只做本地规划 | 待审 |
| `--dm gemini-replay` | 仅读本地 Gemini 缓存，无需密钥 | 标记 `cache_miss` |
| `--dm replay` | 仅读本地 Jev 缓存，无需密钥 | 标记 `cache_miss` |
| `--dm gemini` | 向 Google 发送选中的原译文和问题 | 失败停止后续远程调用 |
| `--dm jev` | 向 TypeSafe 发送选中的原译文和问题 | 失败停止后续远程调用 |

想先看真实判断，可以[离线重放 12 个原创片段的 Gemini 应答](../benchmarks/gemini_replay/README.md)。处理自己的书时，先运行本地规划核对选中的范围。只有在允许把片段交给相应第三方处理、接受费用时才启用远程模式。请勿把密钥写入命令、仓库或报告。

### 使用 Gemini Decision 1

已有环境变量 `GEMINI_API_KEY` 时无需配置文件。也可以参考 [配置样例](../.env.example)，把密钥放在本地 `.env`，显式传入 `--env-file .env`。只读取示例中的四个字段，文件内的值优先，不执行脚本或变量展开。`GEMINI_PROXY` 可选，支持不带凭据的 HTTP(S) 代理。只接受固定的 Google HTTPS 端点和 `gemini-decision-1`。其他模式不读配置文件。

下面第一条命令**会外发片段并可能收费**。先用 3 个请求筛查，第二条命令让 Agent 在本地找出模型最不同意的 3 个窗口，不打印书本文字。

```sh
uv run python -m bookalign.review out/alignment.json --mode audit --dm gemini --env-file .env --output out/audit.json --cache-dir out/decisions --max-requests 3 --max-input-tokens 300000 --max-usd 0.03
uv run python skills/bookalign-labse/scripts/inspect_review.py out/alignment.json out/audit.json --below-agreement 0.5 --limit 3 --max-chars 0
```

使用 `--dm gemini-replay` 可在本地复查已有的筛查和追问结果。若只有筛查缓存，尚未问过的细节会保留为 `cache_miss`。切换为 `--dm gemini --env-file .env` 后会对缓存未命中且预算允许的部分发请求，包括上次未完成的筛查。

```sh
uv run python -m bookalign.review out/alignment.json --mode cascade --dm gemini-replay --cache-dir out/decisions --output out/cascade.json --html out/cascade.html
```

### 使用 Jev

设置环境变量 `TYPESAFE_API_KEY`。下面第一条命令只读本地缓存，第二条**会外发片段并可能收费**。

```sh
uv run python -m bookalign.review out/alignment.json --output out/replay.json --dm replay
uv run python -m bookalign.review out/alignment.json --output out/suggestions.json --dm jev --max-requests 50 --max-input-tokens 200000 --max-usd 0.01
```

### 如何理解预算

一次运行默认最多 250 个请求，筛查和追问共用上限。无自动重试或模型降级。相同输入、候选、问题、批次和模型可以复用缓存。缓存默认在报告旁的 `decision-cache/`，可用 `--cache-dir` 指定。只保存请求指纹、模型、白名单中的答案与用量。损坏的缓存交给人工检查，不自动付费重查。**重新运行会重新计算预算**，跨进程没有共享额度。

| 固定模型 | 默认输入上限 | 默认费用上限 | 单次发送前预留 | 每百万输入 Token 估价 |
| --- | ---: | ---: | ---: | ---: |
| [gemini-decision-1](https://aistudio.google.com/docs/models/gemini-decision-1) | 300,000 | 0.03 美元 | 262,144 | [0.10 美元](https://aistudio.google.com/docs/pricing#gemini-decision) |
| [jev-1.16.0](https://docs.typesafe.ai/api/system-one) | 200,000 | 0.01 美元 | 65,536 | [0.042 美元](https://docs.typesafe.ai/models) |

- 本地跳过超过 24,000 字节的序列化请求。字节限制只控制上传大小。为避免低估未知的格式开销，每次发送前预留整个上下文，拿到用量再释放差额。余额不足一次预留时提前停止。例如 Gemini 的起始预留是 262,144 Token 和 0.0262144 美元，设置 `--max-usd 0.01` 会阻止所有新调用。想少量试用可保留默认 Token 和费用上限，再用 `--max-requests 1` 限次。
- [Gemini Decisions API](https://aistudio.google.com/docs/decisions-api) 的共享输入只计一次，问题与选项也占输入 Token。读取 `usage.total_input_tokens`，输出 Token 为 0。Jev 读取 `usage.input_tokens`。同样是 800 个输入 Token，按表内标准价估算，Gemini 为 0.00008 美元，Jev 为 0.0000336 美元。模型分词可能不同，实付以账单为准。
- `usage.estimated_usd` 估计本次新增用量。`cache_hits`、`replayed_input_tokens` 和 `replayed_value_usd` 分别记录复用的请求、输入 Token 和按标准价估算的等值费用。缓存命中不占新增预算。失败时只报告错误类别和可用的 HTTP 状态码。无法确认的用量保留在 `unconfirmed_reserved_tokens` 和 `estimated_usd_with_reservations` 中。

## 模型判断什么

### 只筛查分歧

如果只想让 Agent 或人优先看可疑的配对，先试 `--mode audit`。下面的命令只生成本地计划，添加 `--dm replay` 可以读取已有缓存。

```sh
uv run python -m bookalign.review out/alignment.json --mode audit --output out/audit.json --html out/audit.html
uv run python skills/bookalign-labse/scripts/inspect_review.py out/alignment.json out/audit.json --flags-only --limit 3 --max-chars 0
```

每窗只提供当前配对，问一个 [Noul 问题](https://docs.typesafe.ai/primitives/noul)。按优先级把最多 4 窗装进同一请求，每窗独立提问。超过 24,000 字节就提前分批，单窗过长则留给人工。`--audit-batch-size` 可设为 1～8，设为 1 可以禁止多个片段共享上下文。多窗可能相互干扰。缓存匹配整个批次，改变批次组成需要重新评估。每个批次按一次请求计入预算。

模型同意现有配对的概率记为 `agreement_probability`。达到阈值标为 `agree`，反对的概率达到阈值标为 `flag`，其余为 `review`。这些概率未经本任务校准。筛查不给出新路径，也不锁定窗口。`inspect_review.py --below-agreement 0.5` 按同意概率从低到高列出不足 0.5 的窗口。没有概率的窗口单列数量 `unscored`，应另行检查。

### 只在可能错位时追问

`--mode cascade` 先完成上面的筛查，按同意原配对的概率从低到高，**只追问低于 0.5 的窗口**。这是分配请求的界线。建议的置信阈值 `--threshold` 仍为 0.85。初筛无应答不会触发追问。规划模式无法预知判断结果，`planned_requests` 此时只计筛查，得到应答后才包含 `planned_followups`。实际用量始终以 `usage` 为准。

追问时让模型逐段选择译文。优先把原句和译文写进问题与选项，过长时改用编号。单窗仍超限就留给人工。`--followup-batch-size` 默认 1，最多 4。问题前缀区分窗口，但共享上下文仍可能影响答案。只想筛查时使用 `audit`，从而省去详细选项的费用。

- 同一场景判断和所有选项都过阈值，且重建合法、与原方案不同，才给出 `suggested_path`。筛查与详细判断冲突时保留待审。
- 未达阈值，但逐段首选均超过 0.5、可组成不同的合法路径时，提供 `alternative_path` 供人工比较。即使模型对整窗有疑问，也可以查看这个备选。它不计为建议，不会写回书籍。无法判断、没有任何对应、交叉和局部重叠都不会给出备选。
- 校对页的「有分歧」和 `inspect_review.py --flags-only` 包含 `flag`、`suggest` 和有备选的窗口。页面默认展示原方案。仍应抽检同意项，核对无应答项和 `followup.reason`。

### 给出具体调整建议

- `--mode links`（默认）让每个原文单元在邻近的译文单段、连续两段、原范围、删节或无法判断中选择。允许多个相邻原文共用同一译文范围。程序还原单调路径，补齐增译。交叉、局部重叠和完全无对应的选择都会退回人工。
- `--mode paths` 从固定边界的整条候选中选择。首个选项总是当前路径，`--candidates` 默认 5。候选中可能没有正确答案。
- 这两种方式都附加一个 [Noul 问题](https://docs.typesafe.ai/patterns/companion-noul) 检查整个窗口是否成立。校验应答类型、选项、归一化和最高概率。默认 `--threshold 0.85` 同时约束窗口及每个选项的概率，该阈值尚未用人工标签校准。
- `agree` 表示模型同意现有路径，`suggest` 表示给出另一条合法路径，`review` 表示尚无足够证据。分数随候选集合变化，不能视为整窗正确率。程序不会自动修改配对或启动通用 LLM。

## 如何接入另一个模型

实现 [DecisionBackend](../bookalign/decisions.py)，声明提供方、固定模型版本、单次输入上界和每百万输入 Token 价格。将供应商返回值转换成 `model`、`usage.input_tokens`、`answers` 三项，再通过 [DecisionSession](../bookalign/decision_session.py) 注入 `review()`。费率不同或另收输出费的服务需先补齐预算逻辑。参考 [纯离线测试](../tests/test_decisions.py)。
