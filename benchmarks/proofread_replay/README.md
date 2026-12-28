# 跨对齐器校对的离线重放

从仓库根目录运行一次，输出目录须为空。

```sh
uv run --locked python -m benchmarks.proofread_eval --output out/proofread-demo
```

只用基础依赖，既不下载权重，也不发远程请求。`labse.json` 保存了在本机 CPU 上用 Bertalign 和 LaBSE 得到的两章句级路径。重放时从 EPUB 重新抽句，核对两侧句子清单的指纹后才放回这两条路径。`length` 直接重跑纯 CPU 的 `length-anchors`。

`answers.jsonl` 是 64 条实测 Gemini Decision 1 应答，保留问题指纹、型号、选择、概率及用量，合计 48,384 个输入 Token。程序把它们展开到输出目录的 `cache/`，再由正式校对入口按实际问题查找，未命中就报错。仅有 [原创短例](../decision_cases.json)、[港口故事](../mini.json)和[钟表铺故事](../proofread_cases.json)参与。不同实验复用相同应答，不能把表中各行的 Token 加起来当作账单。

## 先看同一对 EPUB

打开 `labse/review.html` 和 `length/review.html` 对照。两章英中短篇合计 27 段原文和 27 段译文。第一章中间漏译了一段，十段后又出现一句增译。第二章有合理的拆译和合译。

| 初稿 | 原配对数 | 原文错配段 | 译文错配段 | 原文最长连续错位 | 待查窗口 | 建议 / 备选 | 请求 / 问题 | 输入 Token |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 轻量段落 `length` | 27 | 14 | 14 | 11 | 3 | 0 / 2 | 13 / 89 | 14,345 |
| Bertalign ＋ LaBSE 句级 `labse` | 40 | 1 | 1 | 1 | 5 | 0 / 1 | 6 / 31 | 5,089 |

这里按段落比较每段对应的另一侧单元集合。句级结果先投影到两边都完整结束的段落边界。模拟确认全部备选后，两份结果的段落错配都为零。这是**给定备选都选对时**的结果。两份报告都没有过 0.85 门槛的改动建议。LaBSE 初稿还多出了 4 个没有改法的待查窗口，人工时间没有实测。

在一次 Windows、Python 3.12、CPU 5 线程的本地复跑中，读取两本 EPUB、对齐并构建原版式的初稿分别用时约 0.06 秒与 18 秒。LaBSE 计入首次加载本地权重，未计下载和安装。两种对齐器的分段粒度不同。这是短样本单次观测，不能据此外推整书速度。

本次用 [Google 付费档每百万输入 Token 0.10 美元](https://aistudio.google.com/docs/pricing#gemini-decision)估算，无缓存时校对费分别约 0.001435 和 0.000509 美元。数据来自响应的用量字段，未核对账单。本地重放费用为零。

## 其他对照

| 目录 | 初稿与结果 | 请求 | 输入 Token |
| --- | --- | ---: | ---: |
| `short` | 12 组预设初稿，6 组错误，找回 2 条建议、4 条备选 | 26 | 16,853 |
| `clock` | 用预设初稿保留第二章正确的拆合，第一章长错位得到一个正确备选 | 10 | 10,714 |
| `harbor` | 四章日中短例，轻量初稿的 6 段连续错位经三轮双向判断找回参考路径 | 9 | 6,256 |
| `clock-swapped` | 将同一家店的两章译文对调，两章都暂停并找到正确邻章 | 3 | 2,710 |
| `harbor-swapped` | 将相邻译章两两对调，四章都暂停并找到正确邻章 | 5 | 1,744 |

`short` 的 6 组原本正确的片段中，有 3 组共 4 处仍需查看，未给出错误改法。这个集合参与过提示词调整。追问把文字写进每道题时总计 20,264 个 Token，第一版编号问法用 17,693 个但漏掉一处合译。当前编号问法总计 16,853 个，表内只保存当前实现需要的应答。相同短例上，原来的[按窗口条件追问](../gemini_replay/README.md)用 6 次请求、13,434 个 Token 就找到了 6 条备选。只需筛查分歧时可以优先用原有 `audit` 或 `cascade`。

钟表铺样本在定下当前问法后写成。所有实验都是小规模合成或自写例子，章级对调刻意限定在相邻章节。尚无按作品留出的小说金标准、误修率保证或自动接受阈值。

## 手动重放一份初稿

```sh
uv run --locked python -m bookalign.proofread out/proofread-demo/labse/alignment.json --dm gemini-replay --cache-dir out/proofread-demo/cache --output out/replayed.json --html out/replayed.html
```

每份报告的 `usage.requests` 应为 0。`summary.json` 里的 `requests` 计入读取缓存的逻辑请求，`sent` 单列真实发送次数。示例程序只在自带样本的所有候选都与标注完全吻合时生成模拟人工补丁。`length` 和 `labse` 还会生成 `simple.epub` 与 `source_layout.epub` 并检查链接。请勿把模拟选择用于书稿。操作方法见[校对手册](../../docs/proofreading.md)。
