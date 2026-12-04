---
name: tappreading-xhs-engagement
description: 小红书牛津树阅读求助帖的每日发现、规则与语义混合筛选、意图/状态/痛点标签、TappReading 口语化评论草稿、合规配图、人工审发队列与每日总结 SOP。适用于需要运营奇奇学 TappReading 相关小红书互动、用语义理解识别近 30 天阅读求助、按原文证据生成不像硬广的评论、演示 dry-run 自动化或设计多账号策略的场景。默认不真实外发；涉及真实账号发布前必须获得人工明确确认。
agent_created: true
---

# TappReading 小红书求助帖互动 SOP

## 目标与默认边界

每天产出一个可审、可追踪、可复现的互动批次：候选帖、评论草稿、配图、风险检查、待确认队列和日报。

**默认 `dry_run: true`：不登录、不外发、不绕过验证码或风控。** AI 负责规模化处理，人负责事实、分寸和最终发布。真实账号仅支持人工确认后的手动发布路径；自动直发不在默认交付范围内。

## Step 0：能力探测与降级

| 能力 | 探测方式 | 缺失时降级 |
|---|---|---|
| Python 3 | `python3 --version` | 由任意 AI 工具按同一规则生成 JSON 与 Markdown |
| 联网 / 浏览器 | 能否打开小红书搜索结果并读取帖子 | 使用人工导出或样例 JSON，不伪造实时检索 |
| 定时调度 | cron / GitHub Actions / 平台定时任务 | 人工每日执行一条命令 |
| 语义模型 | OpenAI-compatible 环境变量或宿主 AI 的结构化输出能力 | 使用合成 fixture 演示，或回退关键词规则并标注 |
| 图片导出 | SVG 转 PNG 工具 | 保留 SVG，发布前人工导出 |

浏览器检索只读取公开页面，不自动登录、不绕过访问限制。将帖子规范化成 `data/sample_posts.json` 同构 JSON 后即可复用后续流程。

## Step 1：检查配置与产品事实

1. 阅读 `config/keywords.json`、`config/strategy.json`、`config/content_strategy.json`。
2. 阅读 `references/product-notes.md`；只有 `config/product_points.json` 中同时满足 `verified: true`、`enabled_for_generation: true` 且有证据的卖点才能进入评论。来源核查不等于亲测，评论趋势必须保留归属。
3. 没有已启用卖点时使用通用了解建议，不编造功能、效果、授权、价格或使用经历。按痛点与具体情境选择卖点前，不得把首个卖点套用到所有帖子。
4. 阅读 `references/brand-voice.md` 和 `references/xhs-risk-policy.md`。

## Step 2：发现与筛选

```bash
python3 scripts/discover.py --input data/sample_posts.json --date 2026-12-04 --output out/discovered.json
```

先执行输入类型、唯一 ID、跨日决定、内容指纹、0～30 天和历史去重等廉价前置边界，再对剩余帖子调用语义模型。支持 ISO、中文、无年份与相对日期；单条异常不得中断整批。语义模型输出相关性、意图、解决状态、多痛点、主痛点、年龄、级别、情境具体度、阅读场景、置信度、整体证据、字段级证据和简短理由。模型不可用、超时或 schema 非法时回退规则并在日报标注。

要求 `evidence / field_evidence` 逐字摘自原文；年龄与级别必须能从对应字段引文重新解析且一致。将低置信、证据缺失或不匹配、主痛点矛盾、商业词 / 已解决规则与语义结论冲突的帖子放入独立 `review_queue`：不得进入正常 Top 8、不得生成评论、不得形成永久排除，次日允许重审。模型 confidence 不视为统计概率，模型不得直接给出优先级分数。

按透明公式计算分数，年龄与级别不得跨维度重复计分；语义模式使用情境具体度与阅读场景标签，规则模式使用对应关键词。明确超出当前目标年龄或已验证级别覆盖范围时将优先级封顶 C。空 `supported_book_levels` 只表示覆盖范围未验证，不得宣称产品支持。按分数、新帖、帖子 ID 稳定排序；同批次重复 ID 整组隔离；完全相同正文跨作者去重；只有稳定 `author_id` 才启用同作者限制与相似判断。

输出结构化 `score_breakdown`、评分版本、配置快照、前置跳过数、数据质量提醒和逐项理由。`post_decisions.json` 保存决定、`next_review_at`、内容哈希及配置 / 评分 / prompt / 模型版本；正文编辑或旧排除的版本变化允许重审。`--force` 只撤销指定日期的状态，不得清空其他日期。每日上限统一在 `discover.py`。

## Step 3：生成评论草稿与配图

```bash
python3 scripts/draft.py --input out/discovered.json --output out/drafts.json --content-mode file
```

每帖按情境关键词、主次痛点匹配至多一个已启用产品卖点，再由内容大模型结合原帖细节生成 3 种真实不同的口吻。内容模型只可使用所选卖点的允许事实，品牌最多出现一次；年龄、级别、复发状态与多痛点仅使用通过字段证据复验的标签。筛选灰色队列不得生成草稿。

模型输出必须带逐字 `used_evidence`，并通过产品点一致性、禁用词、虚构经历、未支持功能、AI 腔、长度和三条相似度检查；任一输出不合格时该帖回退模板并在日报记录。`--content-mode auto` 缺少模型配置时明确回退；`file` 使用合成 fixture，不代表真实模型效果。真实模型使用 `CONTENT_API_BASE / CONTENT_API_KEY / CONTENT_MODEL`，也可复用 `SEMANTIC_*`，凭据只放环境变量。配图只使用产品授权素材或模板信息卡，不盗图、不使用他人儿童照片。

## Step 4：人工审发队列

```bash
python3 scripts/review_queue.py --input out/drafts.json --output out/review.md
```

逐条检查：帖子是否仍是真实求助、评论是否回应原帖、产品点是否有证据、是否像广告、配图是否合规。人工选择口吻并记录 approve / reject；不批量自动批准。

## Step 5：账号配置与发送闸门

```bash
python3 scripts/accounts.py add --id main --label 主账号 --daily-limit 1
python3 scripts/review_queue.py --input out/2026-12-04-drafts.json --output out/review.md --approve draft-demo-001
python3 scripts/send_comments.py --drafts out/2026-12-04-drafts.json --account main --mode dry_run
```

- 账号元数据保存在被 Git 忽略的 `config/accounts.local.json`；登录态由 `xhs_auth.py` 人工扫码保存到 `secrets/`。
- `dry_run`：默认，只记录「未外发」。
- `manual`：仅接收人工 approved 项，生成手动发布清单。
- `browser`：可选 Playwright 半自动实现，需显式选账号、启用账号、通过额度 / 冷却 / 间隔检查并加 `--confirm`。选择器必须实测校准；默认只填入，由人点击发送。
- 全局真实外发上限默认 0；遇到验证码、异常提示、评论不可见或账号风控信号：立即停止、记录并冷却账号。不得绕过验证码或频控。

## Step 6：每日总结与反馈回流

```bash
python3 scripts/report.py --date 2026-12-04 --discovered out/discovered.json --drafts out/drafts.json --output out/report.md
```

日报包含发现数、入选数、独立筛选复核数、语义前置跳过数、淘汰原因、待审 / 已批准 / 真实外发数、评论与配图、异常及次日建议。评论存活、回复、点赞等反馈由人工补入 `state/feedback.json`，用于调整关键词和口吻；没有反馈时明确写「暂无」，不伪造增长数据。

## 一键演示

```bash
python3 scripts/run_daily.py --sample --date 2026-12-04 --semantic-mode file --content-mode file
```

第二次执行应被 `state/run_dates.json` 的日期锁拦截而没有新增候选；跨日由 `seen_posts.json` 和 `post_decisions.json` 共同去重。确需重跑同一日期必须显式 `--force`；该操作会重建并覆盖当日审稿文件，先备份人工批准结果。演示数据全部为合成数据，不是小红书真实帖子。

## 多账号策略（只设计，不实装）

账号池字段包含用途、状态、每日上限、最近活跃与健康度；策略层负责单帖单账号、轮换、冷却、失败隔离。默认单账号 + 人审，因为矩阵账号与自动化组合会显著放大平台风险。不实现设备指纹伪装、批量注册或验证码绕过。

## 完成验收

- [ ] 同一套文件可被不同 AI 工具理解，无私有工具硬依赖
- [ ] 离线样例一键跑通，第二次运行无重复候选
- [ ] 评论无虚构体验、无未验证产品点、无夸大承诺或硬导流
- [ ] 全程零真实外发，异常会停止并留下记录
- [ ] 有待审队列、日报、状态文件和已知限制
