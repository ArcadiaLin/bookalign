# 小窗口决策复核

适合已有 `alignment.json` 的读者。原有 Bertalign 结果、CPU 段落结果都能用。程序只写建议，保留输入原样。先看本地规划。

```sh
uv run python -m bookalign.review out/alignment.json --output out/review.json
```

独立 Skill 可直接运行 `python skills/bookalign-labse/review.py` 并传入相同参数。环境变量中即使已有密钥，默认也不发请求。报告只含区间、路径、判断依据、概率、统计和输入指纹。原始对齐 JSON、抽取文件和可视化预览含正文，请留在本地。

## 哪些段落需要检查

- 各章、切片任务和人工锁定区分别处理。单边缺失、代价差小、可疑拆合会触发复核。相邻范围先合并，疑点窗口最多 12 个对齐步骤，抽检窗口最多 8 步。已被规则明确识别的译注可以跳过。
- 默认每 32 步从未命中规则的部分抽查一小段，捕捉等长错位。`--stride 0` 可关闭。队列按风险排序，每 3 个风险窗口穿插 1 个抽检窗口，按全书分布安排抽检。单边空窗和超大分组没有可选路径，交给人工。
- `planned_requests` 和 `planned_questions` 是缓存、大小和预算检查之前的规划量。报告按阅读顺序列出窗口，`rank` 为处理次序，`pairs` 为全书配对索引，0 起算、左闭右开。`source` 和 `target` 的坐标相对于当前章或切片内的输入序列。
- `path_margin` 是搜索带内排除当前一步时的最小额外代价。Bertalign 的固定分数标为 `placeholder`，旧 JSON 默认 `unknown`，后二者不触发低代价差判断。

## 明确选择是否使用 DM

| 参数 | 数据流向 | 缺结果时 |
| --- | --- | --- |
| `--dm off`（默认） | 只做本地规划 | 待审 |
| `--dm replay` | 只读本地缓存 | 标记 `cache_miss` |
| `--dm jev` | 仅对未命中、预算允许的窗口向 TypeSafe 发送原译文和问题 | 失败停止后续远程调用，保留已有结果 |

仅在确认允许把选中片段交给第三方处理、接受费用且已通过环境变量设置 `TYPESAFE_API_KEY` 时使用第三种模式。不要把密钥写入命令、仓库或报告。

```sh
uv run python -m bookalign.review out/alignment.json --output out/replay.json --dm replay
uv run python -m bookalign.review out/alignment.json --output out/suggestions.json --dm jev --max-requests 50 --max-input-tokens 200000 --max-usd 0.01
```

缓存默认在报告旁的 `decision-cache/`，可用 `--cache-dir` 指定。键包含模型版本、提供方、问题、候选、原路径和原译文的散列。缓存只保存白名单中的答案与用量。相同内容可重放并调整阈值。损坏的缓存会留给人工检查，不自动付费重查。

### 如何理解预算

一次运行对应一部书的一次审查，默认上限为 250 个请求、200,000 输入 Token 和 0.01 美元。重新启动会重新计算预算，跨进程没有共享额度。无自动重试或模型降级。一次请求共享片段，可以包含多个问题，问题数与付费请求数分别记录。

当前适配器固定使用 [TypeSafe System One](https://docs.typesafe.ai/api/system-one) 的 `jev-1.16.0`，按[模型标准价](https://docs.typesafe.ai/models)每百万输入 Token 0.042 美元估算，忽略限时折扣。以 800 输入 Token 为例，单次约 0.0000336 美元，50 次约 0.00168 美元。此为假设用量。实际 Token 取响应的 `usage.input_tokens`，实付以提供方账单为准。

本地跳过超过 24,000 字节的序列化请求。该限制只控制上传大小。每次发送前按 65,536 Token 的保守上界预留费用和输入额度，拿到用量再释放差额。因此余额低于一次预留时会提前停止，特别小的 Token 或费用上限可能使请求数为零。超时等无法确认用量的请求计入次数，另列 `unconfirmed_reserved_tokens` 和包含预留的估计上界。缓存命中不计新增请求和费用。

## 模型判断什么

- `--mode links`（默认）让每个原文单元在邻近的译文单段、连续两段、原范围、删节或无法判断中选择。允许多个相邻原文共用同一译文范围。程序还原单调路径，补齐增译。交叉、局部重叠和完全无对应的选择都会退回人工。
- `--mode paths` 从固定边界的整条候选中选择。首个选项总是当前路径，`--candidates` 默认 5。候选中可能没有正确答案。
- 两种方式都附加一个 [Noul 问题](https://docs.typesafe.ai/patterns/companion-noul) 检查整个窗口是否成立。校验应答类型、选项、归一化和最高概率。默认 `--threshold 0.85` 同时约束窗口及每个选项的概率，该阈值尚未用人工标签校准。
- `agree` 表示模型同意现有路径，`suggest` 表示给出另一条合法路径，`review` 表示尚无足够证据。分数随候选集合变化，不能视为整窗正确率。程序不会自动修改配对或启动通用 LLM。

## 如何接入另一个模型

实现 [DecisionBackend](../bookalign/decisions.py)，声明提供方、固定模型版本、单次输入上界和每百万输入 Token 价格。将供应商返回值转换成 `model`、`usage.input_tokens`、`answers` 三项，再通过 [DecisionSession](../bookalign/decision_session.py) 注入 `review()`。费率不同或另收输出费的服务需先补齐预算逻辑。参考 [纯离线测试](../tests/test_decisions.py)。
