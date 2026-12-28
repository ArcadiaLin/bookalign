# BookAlign 技术说明

[README](README.md) 给出从两本 EPUB 到校订版的命令。这里记录程序如何决定一段文字去哪里、哪些结果可以复用，以及现有验证的边界。

## 一次制作会留下什么

| 阶段 | 主要入口 | 可复用的结果 |
| --- | --- | --- |
| 读取两本书 | [api.py](bookalign/api.py) | 两份 `BookExtraction`，含文字及原书位置 |
| 选章与切片 | [plan.py](bookalign/plan.py)、[slices.py](bookalign/slices.py) | 带版本指纹的 `slices.json` |
| 对齐前诊断 | [diagnostics.py](bookalign/diagnostics.py)、[diagnostic_review.py](bookalign/diagnostic_review.py) | 无正文 JSON、可选本地 HTML |
| 分章对齐 | [pipeline.py](bookalign/pipeline.py)、[align/](bookalign/align/) | `alignment.json`，含配对顺序及单边内容 |
| 本地筛查与可选 DM | [review.py](bookalign/review.py) | 不含书籍片段的窗口报告，可选含片段的 HTML |
| 人工校对 | [corrections.py](bookalign/corrections.py) | 独立补丁和带锁定记录的新 JSON |
| 回写与检查 | [builder.py](bookalign/epub/builder.py)、[audit.py](bookalign/epub/audit.py) | 双语 EPUB、两端覆盖和本地跳转报告 |

CLI 可以自动选章、使用计划或重建已有对齐。Skill 构建脚本要求明确提供计划或对齐文件，额外保存两侧抽取、切片清单、覆盖报告、校对队列和链接诊断。两条路径都可以离线制作段落初稿。

## 从原书定位到句段

[读取器](bookalign/epub/reader.py) 按 spine 顺序处理文档，跳过导航文档和非 XHTML 项。`Segment.chapter_idx` 表示原书 spine 位置。`ChapterInfo.chapter_idx` 是章节清单的连续下标，`spine_idx` 才是原文件位置。导航页和空文档会使两种编号不同。两本书的 spine 也互不通用。

[抽取器](bookalign/epub/extractor.py) 使用 [filtered_preserve 规则](bookalign/epub/tag_filters.py)。每个可读块只遍历一次，得到原始 HTML、可读文字跨度、段落 CFI、跳转信息和分类依据。`align` 进入对齐，`retain` 单独保留。图片、公式和 ruby 注音等元素不充当正文。对结构复杂的输入，应对照原书检查过滤决定。

`extract_book` 默认同时生成段落和句子视图。句子包含所属段落、字符范围和独立 CFI。`granularity="paragraph", include_sentences=False` 可以省掉分句，此时句子清单为空，句子计数为 0。CLI 的 CPU 直跑、段落计划执行和纯段落 JSON 重建采用这条路径。自动对齐和覆盖检查共用同一批抽取对象。

句级抽取把分句结果的非空白字符与整段原文顺次核对。仅空白不同，保留原文和原始偏移。分句器漏掉字符或改变标点时，回退到完整段落。旧句级稿如出现缺口，需从原书重新抽取和对齐。

## 选章、过滤和双端核对

[章节匹配](bookalign/chapters.py) 用动态规划在两列有序文档中选择配对或跳过。代价考虑单元数量、书中相对位置、标题序号和附文特征。`structured` 是 CLI 默认。`raw` 保留更少的结构约束。Skill 的旧 `service.suggest_chapter_matches` 继续提供原有权重的建议，制作计划用两端共享的 `plan.py`。

`chapter_id` 在一份抽取内唯一。它可以用来找记录，无法证明两版章节语义相同。前言、译者序、合章和拆章容易导致整体偏移。检查 `unmatched`、`possible_paratext`、`uneven_paragraph_counts`、`review_continuation` 和第一处正文开头。确认分章后编辑 `jobs`。

结构化选章会读取文档标题和开头独立章题。两书都出现且各自唯一、前后连续、顺序一致的章号可限制错配。段落计划遇到一侧多出一份无章号的文档时，尝试用长度路径找切点，要求接缝两侧各有一个邻近的双向词汇匹配。切片仍用原始文档、段号和独立 `job_id`，详见[跨文件章节](docs/reading-edition.md#跨文件章节)。

[结构诊断](docs/structure-diagnostics.md)复用选章时的接缝证据、切片校验和阅读版的注释索引。复查时以当前任务为准，重新找候选切点。按段落坐标汇总句级任务。严格排版遇到注释问题会报错，诊断则按文件列出问题。星号补注的候选定位与实际插入共用一段逻辑，诊断只定位。

篇幅检查用两边各至少 6 段、各至少 200 字的可比任务计算译原字数比。至少有 3 组时取中位数，偏离达到 1.7 倍或反向达到 1.7 倍才标记。若两边各有至少 3 份含正文的文件且数量相差至少 3 倍，或至少 4 组任务篇幅或段数异常且占双侧任务一半以上，先核对整本切分，暂停局部 DM。以上是筛查启发式，未在独立书目上校准。

带明确脚注或尾注语义的容器内，子段落随注释保留。引用注号的正文仍可参与对齐。已有对齐稿保留原坐标。重新抽取后应复核旧切片与选段数量。

- 任务使用唯一的 `job_id`。两侧各指定一章和可选的段落区间。段号从 0 开始，两端均包含。对齐范围必须按书中顺序前进。
- 一侧有意保留的内容可以独立成任务，记录 `retain_reason`。`--keep-unmatched` 将未配对章节显式保留。`unmatched` 列表提供编辑提示，执行以 `jobs` 为准。
- 新计划的 `source_inventory_id` 和 `target_inventory_id` 绑定语言、章节 ID、spine 位置、段落号与文字。它们不涵盖所有样式和资源文件。
- `inspect_slice_plan` 在推理前查重叠、倒序、空切片和漏选正文。`inspect_alignment` 核对实际输出的两端单元，检查文本、可用 CFI、顺序、重复和句子缺口。自动对齐、执行计划及从 JSON 重建都核对覆盖。`--allow-partial` 只允许正文仍有缺口的预览。
- `complete` 表示抽取出的正文都有去向。`paired_units`、`single_sided_units`、`retained_units` 分开计数。保留一整章可以满足覆盖要求，仍需检查该章是否应该配对。抽取前已漏掉的内容无法靠此检查发现。

### 整本跨文件重分章

诊断提示两边文件切分悬殊时，可以显式运行 [rechapter](bookalign/rechapter.py)。[logical](bookalign/logical.py) 在抽取顺序上取章号，逐卷比较章号序列，单列章外区间。[reflow](bookalign/epub/reflow.py) 只重组边界需要调整且能安全复制的工作本。回读后逐段核对原文及目标文档，再把两本工作本交给原有切片检查。原书坐标、工作本坐标和 SHA-256 一并写入映射。

切片每侧可选布尔值 `include_headings`，默认关闭。开时额外纳入 `chapter_heading`，其余保留块继续按原策略处理。常规对齐器和校对器无需理解跨文件映射。详见[工作本流程](docs/structure-diagnostics.md#按连续章号重建工作本)。

## 对齐器如何替换

实现 [BaseAligner.align](bookalign/align/base.py)，接收两侧有序字符串，返回一列 `(原文索引列表, 译文索引列表, 分数)`。索引从 0 开始，每步在各自一侧连续，允许一侧为空。[align_segments](bookalign/align/aligner.py) 检查边界与顺序，将未报告的间隙补成单边步骤。对齐器无需处理 EPUB、CFI 或供应商无关的审查策略。

`AlignedPair` 记录两侧原始 `Segment`、分数、任务 ID 和人工锁。`AlignmentResult` 记录语言、粒度、抽取模式、`score_kind`、`aligner_name`、有序路径和两侧保留清单。内置 CPU 对齐器只能处理段落。Bertalign 默认处理句子，显式切片也可提供段落单元。

### 纯 CPU 段落方案

[长度代价](bookalign/align/length.py) 使用切片内两种文字的字符长度比和双侧正态尾概率。动态规划考虑 `1:1`、`1:2`、`2:1`、`2:2`、`1:0`、`0:1`。搜索从对角线附近开始，最佳路径触及受限边缘时尝试扩大搜索带。超出单元格预算则提示拆分。带外路径可能更优。

`length-rules` 额外使用数字、问号和译注标志。只有两版问句比例可比时才启用问号线索。`length-anchors` 还会提取[低频共有词或汉字](bookalign/align/anchors.py)，要求双向唯一最佳匹配，给包含这些锚点的步骤减小代价。它允许路径忽略误导性的同形词。英中书籍缺乏相同词形时收益有限。

`path_margin` 是在最终搜索带内禁止当前一步后，最佳替代路径多付出的代价。利用前向和反向代价，在每步起点之后的对角线上比较跨越该位置的其他边，无须为每一步重跑整章。缺少替代证据时记 0。这个值只能比较同一代价体系下的路径。

### 语义对齐与兼容

[Bertalign 适配器](bookalign/align/bertalign_adapter.py) 延迟加载本地依赖和多语模型，使用句向量及动态规划。CLI 默认设备为 CUDA。`--enable-local-realign` 是原有自动句级流程的局部重试选项，不能和切片计划、CPU 段落对齐或 JSON 重建组合。Skill 另保留显式 Hugging Face 推理适配。基础安装不需要这两种模型路径。

Bertalign 的固定 `1.0` 标为 `placeholder`，缺少类型的旧记录标为 `unknown`。两者均不用于判断路径代价差。人工改过的步骤可为 0 分并标记 `locked`。

## 用有限的语义判断找错

[规则](bookalign/align/windows.py) 在章节、任务和人工锁定边界内挑出低代价差、可疑拆合与单边内容。相邻疑点合并，长段平稳区域做独立抽检。窗口索引左闭右开，与计划的段落边界约定不同。候选包含当前路径，并在普通备选之外给删增路径留位。

[决策问题](bookalign/decisions.py) 提供三种粒度。`audit` 只问当前关系是否成立，多窗可共享一个请求。`links` 逐段选择译文范围，由本地程序重建单调路径并拒绝冲突。`paths` 选择整条路径。候选可能全部错误。程序对不确定、矛盾、无缓存和超预算分别记录原因，保留原路径。

`cascade` 复用筛查和逐段判断。先按风险与抽检顺序筛查，再按同意原路径的概率从低到高追问低于 0.5 的窗口。追问通常在选项中写出译文，单窗超长时退回编号。合批时每个窗口有独立的问题前缀，校验全部应答后再拆回窗口。低置信的合法路径只作备选，原始配对不变。

默认 `--dm off`。可注入一个 [DecisionBackend](bookalign/decisions.py)，由 [DecisionSession](bookalign/decision_session.py) 管理缓存、请求、Token 和费用。Jev 发送结构化 `state`，[Gemini](bookalign/gemini.py) 发送序列化的 `input`，将 `usage.total_input_tokens` 转为共享输入计数。Gemini 通常不回显模型 ID，缓存采用请求时的固定型号。预算按一次运行计算，筛查、追问共用。请求失败会停止后续远程调用。阈值未经小说人工样本校准。参数和成本见[决策复核说明](docs/decision-review.md)。

[离线校对页](bookalign/review_template.html) 用文本节点显示片段。导出的补丁绑定对齐文件字节指纹、窗口边界和原路径。应用时重算可编辑范围，验证两侧数量及顺序，拒绝重叠、跨任务和覆盖人工锁。结果另存为新文件。要恢复早期状态，请保留先前的 JSON 和补丁。

### 已有对齐结果的独立校对

[双队列校对](bookalign/proofread.py)按选区、人工锁、任务和两侧章界分区。每区从原有配对拆出[两条有序单元序列](bookalign/align/queues.py)，保存原配对位置、单元边界和句子数。段落投影只在两边同时完整结束时切组，保持原路径的部分沿用已有句级细节。

可选的 `--books` 在本地逐本重建抽取清单。即使只复查小选区，也会先用整份原生初稿核对位置、文字、顺序和唯一性。覆盖按正文段落计，部分句子未覆盖也会记录。仅当用户明确选择 `retain-unmatched` 时，才会将完全未配对文档中的缺失段落作为保留材料加入副本。已配对文档内的漏段和部分段落需另行处理。

先对独立取得的章节节选做判断，再按需对照相邻译章。逐行核对以高同意概率的组为边界，跨批合并疑点。只在至少一个组低于 0.5 且边界清楚时，给两侧游标同时出选择题。互选一致时按各边实际消耗量移动，增删需有明确支持，无法继续就保留原状。完整接回原边界的路径才进入校对页。默认逐行，`--focus` 复用小窗口风险区间和抽检，未抽中的部分单列。

`--follow-drift` 按全查的载荷限制和批大小分批，首轮覆盖风险区及每个抽样区间的中点。包含强分歧的连续低分区触到未选批次时，每侧最多追加一个相邻批次。边界按首轮结果一次确定，防止递归扩大。每个逐行请求可以与相同范围的全查共享缓存。

[导入与导出](bookalign/parallel.py)以有序配对为单位。外部纯文字不附带原版定位。新版 `simple` 用 `bookalign-unit` 保存同侧多单元边界，用属性保存人工锁和同章内任务分界。旧版只按仍可见的边界读取。示例与范围说明见[校对手册](docs/proofreading.md)。

## 成书与链接

- CLI 和 Skill 的默认 `source_layout` 保留原书结构。段落回写以该配对最后一个原文段为锚点。译文新增段优先跟随同一任务、同一译文章节的上一处原文锚点。开头的增译用该范围内第一个锚点。没有可用锚点的整片进入附录。
- `inline` 需要句级结果和可靠的句内定位。混合标签、异常换行和多层嵌套会增加回写风险。排查时可启用 `--emit-translation-metadata`。CLI 保留原有简洁标记，Skill 对中文译文额外应用样式和缩进。
- 译注与其他译文附文分别写入附录。跨文档的同名脚注按原始文档作用域区分。引用和回跳使用输出文档间的相对路径。可用 `python -m bookalign.epub.audit` 独立扫描重复 ID、悬空目标和部分 XML 错误。发现问题时该命令返回非零状态。它不做完整 EPUB 规范校验。
- [附录链接](bookalign/epub/retained_links.py)在所有段落写完后按译本原文档定位，支持目录指向同一附录中靠后的标题。若链接明确指向译本内带唯一 ID 的 `img` 元素，程序会把对应的本地 JPEG、PNG 或 GIF 复制到书内并在附录显示。未定位到的链接留给审计，不下载外部资源。
- `simple` 按配对重新生成文本版，原文和译文保留内容另建纯文本附录。低层 Python 函数 `run_bilingual_epub_pipeline` 为兼容旧调用仍默认 `simple`。需要原版式时显式传入 `builder_mode="source_layout"`。

## 升级、独立分发与验证

- 旧对齐文件缺省 `job_id=""`、`locked=False`、`aligner_name=""`、`score_kind="unknown"`。若先前遗漏段落或版本变更，重建检查会指出缺口或冲突。先保留原件，再重选章节或生成预览。
- 章节 ID 优先使用文档标题或文件名，重复时追加后缀。Skill 与 CLI 现共用短标题、版权行等附文分类。旧计划可能依赖旧 ID 或原先较宽的正文过滤范围，建议重新生成、比对并迁移人工边界。
- 修改共享逻辑后运行 [同步脚本](scripts/sync_skill_core.py)，再加 `--check` 验证。生成文件留在 Skill 内，安装时无需主仓库。Skill 的服务接口、编排、样式偏好与可选远程适配仍保留在自己的目录。
- 参见[开发约定](AGENTS.md)、[实验记录](benchmarks/README.md)和[后续计划](docs/roadmap.md)。当前的合成样例、旧排版受控扰动和德法句级标注分别回答不同问题。切换默认算法前仍需要日中、英中独立作品的人工参考和同输入模型对照。
