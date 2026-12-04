# TappReading 小红书求助帖互动 Skill

一个**工具无关、默认 dry-run** 的每日运营 SOP：筛选近 30 天牛津树阅读求助帖，生成口语化评论与合规配图，进入人工审发队列，输出每日总结。

## 设计哲学

AI 负责规模化，人负责事实、分寸与账号安全。小红书没有为本项目提供公开评论 API，因此默认不真实外发；不实现验证码绕过、设备伪装或矩阵账号风控规避。真实账号必须经过本地配置、人工审稿、指定账号和显式确认，浏览器模式默认由人最终点击发送。

## 已实现

- 前置确定性分流 + 语义相关性 / 意图 / 状态 / 主次痛点 + 0-100 可解释优先级
- 字段级原文证据、年龄 / 级别引文复验、独立灰色复核队列、模型缓存与异常规则回退
- 稳定排序、重复 ID 隔离、跨作者精确去重、稳定作者相似去重、版本化跨日决策
- 情境匹配单个卖点 + 大模型生成 3 种自然口吻；原文证据、AI 腔、虚构经历、相似度检查与模板回退
- 按痛点生成 SVG 信息卡，真实发布前人工检查并导出 PNG
- dry-run / manual / browser 三种适配器；浏览器默认填入后由人点发送
- 本地账号池：添加、启停、健康度、每日额度、冷却期、登录态引用
- 人工审后指定账号发送：仅处理 approved 草稿，校验全局 / 账号额度与最小间隔
- 待确认队列、日报、淘汰原因、反馈回流入口
- 多账号池 schema 与策略说明，不实装矩阵轮换

## 筛选规则 v5：前置分流 + 可证语义 + 灰色复核

**先跑廉价确定性边界。** 输入类型、唯一 ID、跨日决定、内容变化、0～30 天、历史精确 / 相似重复先在 `prefilter_posts()` 处理，只有剩余帖子才调用语义模型。支持 ISO 时间、中文日期、`12-01`、`昨天 / N天前 / N周前`；单条异常不中断整批。日报单列 `skipped_before_semantic`，避免把未调用模型的帖子误记为规则回退。

**语义理解。** 模型输出相关性、意图、解决状态、多痛点与 `primary_pain_point`、年龄、级别、情境具体度、阅读场景、置信度、整体证据和字段级证据。语义结果存在时，不再要求帖子必须命中求助关键词；模型不可用或输出非法时回退到关键词规则，并在日报标注。

**证据与灰色队列。** `evidence` 和 `field_evidence` 都必须逐字摘自原文；年龄与级别还要能从对应引文中重新解析并保持一致。低置信、字段证据缺失 / 不匹配、主痛点矛盾，以及商业词或已解决规则与语义结论冲突，统一进入 `review_queue`：**不进 Top 8、不生成评论、不形成永久排除**，次日可重审。模型 confidence 不是统计概率，也不直接生成分数。

**第二层：0～100 优先级。** 只决定先审哪条，不代表质量概率或采纳率。

| 维度 | 上限 | 透明依据 |
|---|---:|---|
| 求助明确度 | 30 | 明确求助、痛点数；语义模式使用情境具体度标签，规则模式使用情境关键词 |
| 时效 | 25 | 3 / 7 / 14 / 30 天分段，新帖优先 |
| 目标画像 | 20 | 当前年龄范围、级别信息、语义阅读场景；明确超出年龄或已验证级别覆盖范围时优先级封顶 C |
| 互动空间 | 25 | 评论数量与营销评论占领程度；缺失字段使用中性分并给出数据质量提醒 |

A/B/C 阈值、评分版本和完整配置快照随结果保存。`target_age_range_verified: false` 与空 `supported_book_levels` 明确表示产品覆盖范围尚待体验确认；空级别列表只把级别当作信息完整度，不宣称产品支持。每条帖子包含结构化 `score_breakdown`，各维度分数之和必须等于总分。排序依次为分数、新帖、帖子 ID，保证同分结果可复现；主痛点软配额只在同一优先级分组内调整。

**身份与去重。** 同批次重复 ID 整组进入灰色队列，不静默选一条。完全相同正文跨作者也按内容指纹去重，稳定保留新帖再按 ID 决胜；只有稳定 `author_id` 才启用同作者批次限制和历史相似判断。历史精确去重支持同 URL、同内容指纹，近似判断仍限定同作者；历史默认保留 60 天。

**跨日状态。** `state/post_decisions.json` 保存 `content_hash + config_version + scoring_version + prompt_version + semantic_model`。已入选帖正文编辑后允许重审；旧排除结果在内容或筛选版本变化后允许重算。灰色、限流、同作者批次溢出和可修正日期异常次日重审。`--force` 只撤销指定日期的决定、seen 和 history，不再清空其他日期状态；它仍会覆盖当日审稿文件，使用前应备份人工批准结果。

## 语义标签如何驱动评论

语义结果不止用于筛帖，还随帖子进入草稿、审稿队列和日报：

| 标签 | 后续用途 |
|---|---|
| `intent` | 区分阅读求助、购买、分享、推广，决定是否应该生成评论 |
| `status` | `reopened` 使用「之前改善、最近反复」的回应，不套用普通初次求助话术 |
| `pain_points / primary_pain_point` | 主痛点决定核心建议，第二痛点进入拆解版评论；`general` 不得与具体痛点混用 |
| `child_age / book_level` | 仅在对应字段引文存在且解析一致时加入拆解版上下文，不猜测 |
| `evidence / field_evidence / reason` | 给人工审查看整体与每个字段为什么这样判断、为什么这样回复 |
| `review_flags` | 灰色队列的复核原因；正常候选不再携带未解决的语义复核标记 |

默认 `--semantic-mode auto`：配置完整时调用模型，否则明确回退规则。离线演示使用合成 fixture，**不代表真实模型效果**：

```bash
python3 scripts/run_daily.py --sample --date 2026-12-04 --semantic-mode file
python3 scripts/run_daily.py --sample --date 2026-12-04 --semantic-mode off
```

真实模型走 OpenAI-compatible 接口，配置仅放在环境变量，不进入 Git：`SEMANTIC_API_BASE`、`SEMANTIC_API_KEY`、`SEMANTIC_MODEL`，然后使用 `--semantic-mode openai`。结果按 `prompt_version + model + 帖子内容` 缓存在被忽略的 `state/semantic_cache.json`；单帖失败不会中断整批，会回退并记录错误。帖子正文在 prompt 中被明确标记为不可信数据而非指令。

## 大模型口语化评论

`comment_generator.py` 先按原帖情境和主次痛点匹配至多一个卖点，再让内容模型生成共鸣、拆解、轻建议三条评论。模型必须返回逐字 `used_evidence`；品牌只出现一次，禁止虚构经历、未支持功能、营销腔和 AI 总结腔，三条文案不得只是同义改写。不合规或风格不合格的输出会回退模板并记录，人工仍需终审。

```bash
# 合成评论 fixture：验证链路，不代表真实模型效果
python3 scripts/run_daily.py --sample --date 2026-12-04 \
  --semantic-mode file --content-mode file

# 真实内容模型；未配置时 auto 明确回退模板
export CONTENT_API_BASE="https://provider.example/v1"
export CONTENT_API_KEY="<local-only>"
export CONTENT_MODEL="<model-name>"
python3 scripts/run_daily.py --input data/exported_posts.json --content-mode openai
```

也可复用 `SEMANTIC_*` 环境变量。`config/content_strategy.json` 管理卖点路由、长度、风格和相似度阈值；内容缓存保存在被 Git 忽略的 `state/comment_cache.json`。真实内容质量仍需人工盲评，不能把 JSON 校验通过等同于「不像 AI」。

## 快速开始

只需 Python 3，无第三方依赖，不访问小红书，不需要账号。

```bash
git clone <your-private-repo-url>
cd tappreading-xhs-engagement
python3 scripts/run_daily.py --sample --date 2026-12-04 --semantic-mode file --content-mode file
```

输出：

- `out/2026-12-04-review.md`：正常评论审稿队列 + 独立筛选复核队列（后者无评论）
- `out/2026-12-04-report.md`：每日总结
- `out/2026-12-04-drafts.json`：语义标签、匹配卖点、内容模型来源、三种口吻、逐条原文证据、风格 / 合规检查和配图路径
- `out/cards/2026-12-04/*.svg`：自制信息卡

第二次执行新增候选应为 0，由日期锁阻断；跨日由 `seen_posts.json` 与 `post_decisions.json` 共同去重。仓库内的 `examples/` 保留了首轮演示结果。

## 接入真实公开检索

本仓库不伪造实时搜索。由具备浏览器能力的任意 AI 工具读取公开搜索结果，或人工导出，再规范化为以下 JSON：

```json
[{"id":"唯一ID", "title":"标题", "content":"正文", "published_at":"2026-12-01", "author_id":"平台稳定作者ID", "author":"脱敏作者", "url":"公开链接", "comment_count":3, "marketing_comment_count":0}]
```

然后运行：

```bash
python3 scripts/run_daily.py --input data/exported_posts.json --date 2026-12-04
```

支持 ISO 日期时间、`YYYY年MM月DD日`、`今天 / 昨天 / 前天 / N天前 / N小时前`；样例还可用 `days_ago`。`published_at` 优先于 `days_ago`，带时区时间按 `Asia/Shanghai` 归一化。评论数支持数字、数字字符串和 `1.2万`；非法评论数按缺失处理并告警，不中断整批。无法联网时走离线降级，不把样例冒充实时结果。

## 每日调度

**本机 cron**（每天 09:00，路径按实际替换）：

```cron
0 9 * * * cd /path/to/tappreading-xhs-engagement && /usr/bin/python3 scripts/run_daily.py --input data/exported_posts.json >> out/cron.log 2>&1
```

**GitHub Actions**：参考 `examples/github-actions-daily.yml`，仅运行合成样例并上传 dry-run 产物。真实公开检索需要另行接入合法数据来源与凭据管理。

**任意 AI 工具定时任务**：加载 `SKILL.md`，执行能力探测、读取配置、运行流程、返回日报；无 Python 时按同一规则产出 JSON 和 Markdown。

## 产品事实边界

`config/product_points.json` 已根据 TappReading 独立 App 的官方介绍与 Apple 评论 RSS 整理 7 个功能卖点和 1 个体验型卖点，包含适用场景、证据、可用句式和禁用表述。`verified: true` 表示来源已经核查，不等于已亲测或普遍有效。完成情境路由后卖点已启用：每条评论最多匹配一个卖点，没有匹配项才使用通用建议。字段与体验边界见 `references/product-notes.md`。

现有评论用于演示生成结构，不等于最终发布文案；真实使用前必须结合具体原帖与已验证产品点人工精修。

## 人工标注评估

`data/screening_labels.example.json` 只演示 `post_id -> select/reject` 格式，6 条合成标签的 100% 结果**不是实际筛选效果**。真实调参前应积累至少 50～100 条人工判断，并分别观察误放、误筛和 Top K 采纳情况。

```bash
python3 scripts/evaluate_screening.py \
  --input data/sample_posts.json \
  --labels data/screening_labels.example.json \
  --date 2026-12-04 --semantic-mode off

python3 scripts/evaluate_screening.py \
  --input data/sample_posts.json \
  --labels data/screening_labels.example.json \
  --date 2026-12-04 --semantic-mode file
```

脚本输出 precision、recall、误放 ID 和误筛 ID；没有真实标注时不生成虚假指标。

## 测试与验收

```bash
python3 -m unittest discover -s tests -v
python3 scripts/run_daily.py --sample --date 2026-12-04 --semantic-mode file --content-mode file
python3 scripts/run_daily.py --sample --date 2026-12-04 --semantic-mode file --content-mode file
```

验收重点：扩展样例 18 帖，规则与语义 fixture 两种模式均生成 8 条候选、24 条评论、8 张卡，第二次 0 新增，真实外发均为 0。语义 fixture 演示中过期与未来日期 2 帖在模型调用前跳过，灰色队列为 0；专门反例验证灰色样本不会进入候选。54 项测试覆盖作者缺失、ORT 边界、复发误判、重复 ID、跨作者精确去重、字段证据与年龄 / 级别一致性、规则语义冲突、版本重审、当天范围 force、跨日重审、稳定排序、模型异常回退、标签驱动评论、产品卖点来源与情境路由，以及评论原文证据、AI 腔、虚构经历、未支持功能、变体相似度和内容模型回退。运行产物被 `.gitignore` 排除，仓库只保留合成输入和 `examples/` 演示。

## 账号配置与选账号发送

账号元数据和登录态都只保存在本地，`config/accounts.local.json` 与 `secrets/` 已被 Git 忽略。

```bash
# 1. 初始化本地账号池并添加账号；添加后默认 disabled
python3 scripts/accounts.py init
python3 scripts/accounts.py add --id main --label 主账号 --daily-limit 1
python3 scripts/accounts.py list

# 2. 可选：本人扫码保存登录态，需要 Playwright
python3 scripts/xhs_auth.py --account main

# 3. 人工审稿，只批准明确指定的一条
python3 scripts/review_queue.py --input out/2026-12-04-drafts.json --output out/review.md --approve draft-demo-001

# 4. 指定账号演练；只处理 approved，单次默认 1 条，不外发
python3 scripts/send_comments.py --drafts out/2026-12-04-drafts.json --account main --mode dry_run
```

确认真实发送前仍需：启用账号、本人确认平台与广告合规、将 `daily_external_post_limit` 显式调大、校准浏览器选择器，并加 `--confirm`。默认 `auto_submit: false`，脚本只填入内容，由你在浏览器里检查后点击发送；出现验证码、风险提示或操作频繁即停并冷却账号。

## 真实账号发布边界

默认 `daily_external_post_limit: 0`，所以 browser 模式即使配置账号也会被拦截。浏览器发送层是**未实测的可选实现**：小红书页面结构可能变化，必须先用本人账号校准选择器、低频单条验证，不能把 dry-run 成功当成真实发送已验证。评论是否实际可见需人工复核，反馈写入日报。

## 多账号思路

抽象为账号池、策略层、审计日志：记录用途、健康度、每日上限、冷却期；策略层保证单帖单账号、轮换、最小间隔与失败隔离；每次人工批准和发布结果留痕。默认单账号 + 人审，因为多账号矩阵与自动化叠加会显著放大关联风控和软广风险。

## 已知限制

- 不包含真实小红书爬虫；登录态由本人扫码保存，不进入 Git。
- 浏览器发送层未实测，选择器需按当前页面校准；默认填入后人工点发送。
- 语义 fixture 是人工编写的合成测试数据，不是模型实测；真实模型效果必须用人工标注集另行评估。
- 规则与语义都可能误筛；低置信和证据异常进入人工复核，模型 confidence 不视为真实概率。
- SVG 卡片是配图能力演示，发布前需人工导出 PNG 并检查平台规格。
- 评论反馈由人工录入，不伪造点赞、回复、存活或转化数据。
