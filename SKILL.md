---
name: xhs-engagement
description: 小红书目标品类帖子（默认示例为儿童英语绘本阅读求助场景）的每日发现、规则与语义混合筛选、品牌口语化评论、合规配图、人工审发或显式本机全自动发送及每日总结 SOP。适用于运营自有品牌相关小红书互动、识别近 30 天目标用户求助帖、按原文证据生成自然评论和单账号或多账号发送的场景。词表、卖点与风格语料均为示例配置，使用前应替换为自己的品牌内容。默认 dry-run 与人工审发；全自动必须同时获得用户明确要求、本机开关和命令行确认。
agent_created: true
---

# 小红书求助帖互动 SOP（品牌评论自动化）

## 目标与默认边界

每天产出一个可审、可追踪、可复现的互动批次：候选帖、评论草稿、配图、风险检查、待确认队列和日报。

**双模式。** 默认方案 A：自动检索、筛选、生成、配图决策和账号选择，人工审稿后在 UI 审稿页点击「发送这条评论」（双重确认弹窗 → 浏览器自动激活填入并点击提交）或走终端 `send_comments.py --mode browser --confirm`，两种路径发送后都必须人工确认评论可见并补记。可选方案 B：用户明确要求后，在本机显式启用全自动模式，由系统复验并自动批准合格草稿、自动点击发送。两种模式共用额度、身份、图片上传、状态机、防重和日报；默认发送模式为 `--mode dry_run`，真实外发额度为 0，不绕过验证码或风控。dry-run 也检查账号可用性，但不会外发。只处理帖子评论，不实现楼中楼回复。

## Step 0：能力探测与降级

| 能力 | 探测方式 | 缺失时降级 |
|---|---|---|
| Python 3 | `python3 --version` | 由任意 AI 工具按同一规则生成 JSON 与 Markdown |
| 联网 / 浏览器 | `xhs_collect.py` 能否打开小红书搜索结果并读取公开详情 | 使用人工导出或样例 JSON；保存采集错误，不伪造实时检索。真实运营必须安装 Playwright（`pip install -r requirements.txt` + `python3 -m playwright install chromium`） |
| 定时调度 | cron / GitHub Actions / 平台定时任务 | 人工每日执行一条命令 |
| 媒体内容 | `host_bridge.py media` 导出图片 OCR / 视频转写请求，宿主 AI 写入 `data/host_media.local.json` | 有媒体但无 `media_text` 时记录 `media_not_understood`，只用标题正文筛选，不假装理解媒体 |
| 语义模型 | 优先由宿主 AI 按 `host_bridge.py` 的结构化提示词输出；独立运行时可选 OpenAI-compatible 环境变量 | 使用合成 fixture 演示，或回退关键词规则并标注 |
| 真实图片素材 | `config/image_assets.json` 或本地 `image_assets.local.json` 中的授权、隐私与文件检查 | 没有匹配合规素材就不带图，不生成模板信息卡 |
| 全自动开关 | `python3 scripts/automation.py status` | 保持人工审发；不得为省事自动 enable |

浏览器检索只读取公开页面，不自动登录、不绕过访问限制。优先复用 `xhs_auth.py` 由账号所有者保存的登录态；`xhs_collect.py` 输出 `data/collected_posts.json` 与采集元数据，日期缺失、字段异常或页面阻断必须留痕。搜索链接、JSON-LD 发布时间、图片选择器已在单帖只读验收中校准（不同账号或页面改版后需重新校准）；视频选择器仍需更多真实视频帖验证。人工导出时规范化成 `data/sample_posts.json` 同构 JSON 后复用后续流程。

## Step 1：检查配置与产品事实

1. 阅读 `config/keywords.json`、`config/strategy.json`、`config/content_strategy.json`、`config/image_assets.json`；本地私有素材登记可放 `config/image_assets.local.json`。
2. 阅读 `references/product-notes.md`；只有 `config/product_points.json` 中同时满足 `verified: true`、`enabled_for_generation: true` 且有证据的卖点才能进入评论。来源核查不等于亲测，评论趋势必须保留归属。
3. 没有已启用卖点时使用通用了解建议，不编造功能、效果、授权、价格或使用经历；通用模板必须经人工改写并通过同一证据、禁用词和风格校验才能批准，全自动仍会阻断无已验证卖点的内容。本机可将私有覆盖写入 `config/product_points.local.json`。按痛点与具体情境选择卖点前，不得把首个卖点套用到所有帖子。
4. 阅读 `references/brand-voice.md` 和 `references/xhs-risk-policy.md`。

## Step 2：发现与筛选

```bash
# 可选真实公开检索 + 每日流程；需 Playwright，页面选择器需先实测校准
python3 scripts/run_daily.py --collect --collect-account main

# 已有人工导出 JSON 时，也可单独运行筛选
python3 scripts/discover.py --input data/sample_posts.json --date 2026-12-04 --output out/discovered.json
```

采集状态必须区分 `completed / completed_partial / failed / blocked`。0 帖且存在无链接警告或详情错误时按失败处理：生成失败日报、返回非零状态、不写成功日期锁，修复后允许当天重试；有部分结果时保留异常并继续处理。详情页从 `/user/profile/<author_id>` 链接提取稳定作者 ID，无法获取时保留 `missing_stable_author_id`，不得用昵称代替。

先执行输入类型、唯一 ID、跨日决定、内容指纹、0～30 天和历史去重等廉价前置边界，再对剩余帖子调用语义模型。图文帖要做图片 OCR 与视觉理解，视频帖要做整体转写；两者的输出都写入 `media_text`，与标题、正文合并后统一进入规则、语义、卖点和评论链路。AI 工具中使用宿主模型时，先运行 `python3 scripts/host_bridge.py media --input data/exported_posts.json`，逐项读取图片或视频并将 `post_id -> {media_type, media_text, evidence, limitations}` 写入 `data/host_media.local.json`；再运行 `python3 scripts/host_bridge.py semantic --input data/exported_posts.json`，将 `post_id -> 语义 JSON` 写入 `data/host_semantic.local.json`；最后由 `host_bridge.py comments --input data/exported_posts.json` 生成第三阶段请求。请求准备不写批次状态，最终用 `run_daily.py --semantic-mode host --content-mode host --semantic-file data/host_semantic.local.json --content-file data/host_comments.local.json --input data/exported_posts.json` 复验并生成批次。宿主 AI 直接生成结果，不需要 API 密钥。采集和筛选共享 ISO、中文、无年份与相对日期规则，包括刚刚、分钟、小时、天和周；单条异常不得中断整批。语义模型输出相关性、意图、解决状态、多痛点、主痛点、年龄、级别、情境具体度、阅读场景、置信度、整体证据、字段级证据和简短理由。模型不可用、超时或 schema 非法时回退规则并在日报标注；`auto` 已配置模型后的调用故障，以及显式 `openai` 的配置或调用故障，产生的规则排除必须保存 `rules_after_semantic_error` 并在次日重审；`auto` 缺配置的明确规则回退和显式 `off` 模式保持稳定规则决定。

要求 `evidence / field_evidence` 逐字摘自原文；年龄与级别必须能从对应字段引文重新解析且一致。将低置信、证据缺失或不匹配、主痛点矛盾、商业词 / 已解决规则与语义结论冲突的帖子放入独立 `review_queue`：不得进入正常入选队列、不得生成评论、不得形成永久排除，次日允许重审。模型 confidence 不视为统计概率，模型不得直接给出优先级分数。

按透明公式计算分数，年龄与级别不得跨维度重复计分；语义模式使用情境具体度与阅读场景标签，规则模式使用对应关键词。明确超出当前目标年龄或已验证级别覆盖范围时将优先级封顶 C。空 `supported_book_levels` 只表示覆盖范围未验证，不得宣称产品支持。按分数、新帖、帖子 ID 稳定排序；同批次重复 ID 整组隔离；完全相同正文跨作者去重；只有稳定 `author_id` 才启用同作者限制与相似判断。

入选面保持宽口径：凡与目标品类学习/使用相关的真实家长或博主帖（教程、经验分享、阅读记录、绘本分享、求资源、购买咨询、决策纠结）都值得入选互动，不只限求助帖。语义商业拒判收窄到真导流/真交易；弱商业信号记 `weak_commercial_signal` 警告并转入复核，不直接拒判。同作者批次限制由 `config/keywords.json` 的 `same_author_batch_limit`（默认 5）控制，日审限额由 `daily_review_limit`（默认 40，UI 可调）控制；超限与同作者超限属于可重试原因（`RETRYABLE_REASONS`），次日可重审。「0～30 天」硬边界与内容指纹去重不可放宽。

输出结构化 `score_breakdown`、评分版本、配置快照、前置跳过数、数据质量提醒和逐项理由。`post_decisions.json` 保存决定、`next_review_at`、内容哈希及配置 / 评分 / prompt / 模型版本；正文编辑或旧排除的版本变化允许重审。`--force` 只撤销指定日期的状态，不得清空其他日期。每日上限统一在 `discover.py`。

## Step 3：生成评论草稿与配图

```bash
python3 scripts/draft.py --input out/discovered.json --output out/drafts.json --content-mode file
```

每帖按情境关键词、主次痛点匹配至多一个已启用产品卖点，再由宿主 AI 或内容模型结合原帖细节生成 3 种真实不同的口吻。v3 提示词（`comment-v3`）把模型定位为「小红书评论区里一位真实家长」，先写活人评论、五字段事后标注，禁止把 `diagnosis / micro_action / product_bridge / interest_hook` 当填空模板逐段翻译。根据痛点与情境选择 `gentle_peer / practical_peer / information_peer / low_pressure_option` 口语画像；`config/content_strategy.json` 的 `style_examples`（4 口语画像 × 3 层次共 12 条真人语料）注入提示词作为风格示范，是后续调风格的首要旋钮——改示例即改风格，无需改代码。三变体分层：resonance 展开式 60-120 字、breakdown 接楼式 60-110 字、light_suggestion 短评式 25-55 字；对楼主必须用「你」直接对话；语气词（哈哈/诶/确实/真的/说白了）放开使用；可以用「我会先」「我用下来」等第一人称表达个人做法，但严禁虚构自己或孩子使用产品后的经历、效果变化或亲身评价。产品句禁止播报腔（「XX 产品有 A 和 B」），须用主观连接（「我用的就带…」「想省事的话…」）；内容模型只可使用所选卖点的允许事实，品牌词每条评论恰好出现一次（品牌中文名与英文名可分离，具体写法由 `config/product_points.json` 配置）；年龄、级别、复发状态与多痛点仅使用通过字段证据复验的标签；`reviews_only` 类卖点必须带「部分 App Store 评价提到」归因短语。筛选灰色队列不得生成草稿。

v3 模型输出仍必须带逐字 `used_evidence`、`voice_profile` 和每条的 `addressed_detail / diagnosis / micro_action / product_bridge / interest_hook`；`addressed_detail` 只需在原文中连续命中 ≥2 字即可。所有输出通过产品点一致性、禁用词、虚构经历、未支持功能、AI 腔、长度和三条相似度硬校验；任一不合格该帖回退模板并在日报记录。自然度软性 flag（`missing_direct_address` 缺对话感、`product_announcement_tone` 播报腔）不阻断生成，只写入 `risk_checks.naturalness_notes` 供人工审稿参考；`risk_checks.naturalness_flags` 只保留硬 flag。人工改写后结构化依据标记为过时，仅供审稿参考。模板使用明确主痛点、原文证据和相似度检查，但状态必须为 `needs_copy_edit`，不得直接批准或发送。人工改写后复用同一套单条评论校验，状态回到 `pending_review`，再显式批准。`--content-mode auto` 缺少模型配置时明确回退；`file` 使用合成 fixture，不代表真实模型效果。真实模型使用 `CONTENT_API_BASE / CONTENT_API_KEY / CONTENT_MODEL`，也可复用 `SEMANTIC_*`，凭据只放环境变量。

评论生成后再运行配图决策：没有具体产品展示点的评论不带图；有展示点时按「手机实拍动图 > 手机实拍照片」匹配素材，只支持 `live_photo / real_photo`，不使用产品截图。素材必须真实存在于本地、授权与隐私均已人工确认、非 AI 生成，并通过 `pain_points` 与 `product_point_ids` 匹配主痛点和评论卖点。通用阅读实拍可将卖点标签留空；明确不适用当前卖点的素材不得入选。同批次不得重复利用素材。无匹配素材时记录 `missing_real_asset` 并不带图，不得回退到模板信息卡、网络图片或伪造实拍。审稿人改选评论口吻后必须重新判断。运行 `python3 scripts/validate_assets.py` 检查文件、授权、隐私、重复 ID 和标签；静态照片必须解析真实 JPEG/PNG/WebP 内容、尺寸、大小和后缀一致性。浏览器带图发送需同时校准 `image_input` 与上传完成元素 `image_uploaded`，填入后核对评论、等待附件完成，点击前再次确认；失败不得静默降级为纯文字。空库只提示，不视为可实际带图。

## Step 4：人工审发队列

```bash
python3 scripts/review_queue.py --input out/drafts.json --output out/review.md
# 选择第 2 版并批准；切换版本会刷新配图决策
python3 scripts/review_queue.py --input out/2026-12-04-drafts.json --output out/review.md --draft-id draft-demo-001 --select-variant 2 --approve
# needs_copy_edit 模板先改写并复验，再单独批准
python3 scripts/review_queue.py --input out/2026-12-04-drafts.json --output out/review.md --draft-id draft-demo-002 --edit-comment "改写后的完整评论" --evidence "原帖逐字证据"
python3 scripts/review_queue.py --input out/2026-12-04-drafts.json --output out/review.md --draft-id draft-demo-002 --approve
# 明确拒绝并保留审核原因
python3 scripts/review_queue.py --input out/2026-12-04-drafts.json --output out/review.md --draft-id draft-demo-003 --reject --reason "语境不适合"
```

逐条检查：帖子是否仍是真实求助、评论是否回应原帖、产品点是否有证据、是否像广告、配图是否合规。审稿人可切换 1～3 版、人工改写、批准或拒绝，所有操作记录 `review_history`。已批准、已发送或结果未知草稿不可改写；人工拒绝不会被强制重跑覆盖。真实采集或人工导入链接不得标为演示样例。

## Step 5：账号配置与发送闸门

```bash
python3 scripts/accounts.py add --id main --label 主账号 --daily-limit 1
# 单账号即可运行；如需多账号轮换（LRU 自动交替、各自额度），再添加更多账号
# python3 scripts/accounts.py add --id second --label 备用账号 --daily-limit 1
python3 scripts/accounts.py status
python3 scripts/xhs_auth.py --account main
python3 scripts/review_queue.py --input out/2026-12-04-drafts.json --output out/review.md --draft-id draft-demo-001 --select-variant 2 --approve
python3 scripts/send_comments.py --drafts out/2026-12-04-drafts.json --account auto --mode dry_run
# 仅点击但未确认可见后，人工核验并补记；确认后日报才计为成功
python3 scripts/send_status.py --drafts out/2026-12-04-drafts.json --draft-id draft-demo-001 --status confirmed_posted
```

- 账号元数据保存在被 Git 忽略的 `config/accounts.local.json`；登录态由 `xhs_auth.py` 由账号所有者扫码保存到 `secrets/`，并登记其主页的 `xhs_author_id`。UI 账号页可执行账号条目的添加、作者 ID 探测（只读打开首页读取主页链接自动登记）、启停、额度调整与删除（有发送记录的账号仅可停用）；启用前置条件是登录态文件存在且作者 ID 已登记。扫码登录必须由账号所有者在终端完成，UI 不代登录。单账号即可运行（`accounts.py status` 显示 `single_account_no_rotation` 属正常状态），需要轮换时再添加更多账号；不得购买、批量注册或伪造账号。多个账号不得共用登录态文件或作者 ID。
- `dry_run`：默认，只记录「未外发」。
- `manual`：仅接收人工 approved 项，生成手动发布清单。
- `browser`：可选 Playwright 半自动实现，默认 `--account auto` 按最久未使用原则选择可用账号，也可显式指定账号。需启用账号、通过额度 / 冷却 / 间隔检查并加 `--confirm`；每条发送前重新检查。必须校准 `current_account_profile` 并核对当前登录身份；`auth_expired / account_identity_mismatch` 会停用对应账号并停止本批，不能换号重试同一帖。选择器必须实测校准；默认只填入，由人点击发送。
- **发送实操要点（已在真实页面实测校准）**：评论框选择器 `#content-textarea`、发送按钮 `button.btn.submit`、当前账号主页入口 `a.link-wrapper[href*='/user/profile']`，已写入 `config/strategy.json`。浏览器上下文视口固化为 1280×800。**填入前必须先 `click(force=True)` 激活评论框**：未激活态下发送按钮渲染在视口外（y>视口高）且灰色禁用，直接 `fill()` 注入会绕过激活导致人工找不到按钮。人工误点页面空白处会让评论框失焦清空（状态 `filled_not_posted`），恢复 `approved` 后即可重试，不占用额度；`sending` 中间态命令终止后同样恢复 `approved` 重跑。`account_identity_check_unavailable`（身份校验选择器缺失）会误停用账号：排除校准缺失原因后人工改回 `enabled=true / health=ok` 并注明原因。首次发送前先 `--mode dry_run --limit 1` 验证账号池与额度检查通过。
- **UI 发送路径**：审稿页对 `approved` 草稿提供「发送这条评论」按钮（`POST /api/send`，双重确认弹窗），后端以 `--auto-submit --confirm --draft-id` 单条显式授权运行本机 `send_comments.py`——`--auto-submit` 仅在内存注入 auto_submit 授权，不写 `automation.local.json`、不放开额度；发送后状态为 `submitted_unverified`，UI 显示「确认可见 / 评论不可见」按钮（`POST /api/send-confirm`）调 `send_status.py` 补记，或「恢复为可发送」重试。`risk_blocked / submission_unknown` 时端点直接报错并要求人工核验，不自动重试。UI 发送与终端发送共用同一套额度、身份校验、风控停止与防重。
- 是否带图默认遵循 `image_decision.should_attach`；人工可用 `--without-image` 改为纯文字，不能强行给 `not_needed / missing_real_asset` 草稿塞图。实拍动图只进入人工发布清单，需账号所有者在平台确认格式与动态效果，不得静默转为静态图自动上传。
- `submitted_unverified` 表示已点击但未确认可见，占用操作额度和间隔，但不计为发送成功；只有 `confirmed_posted` 才计为确认发送并可见。`submission_unknown` 表示点击前后发生异常、结果不确定，必须人工核验原帖，禁止自动重试。使用 `send_status.py` 补记可见、不可见、失败或允许重试；未确认提交不能直接改回 approved，同一帖不得换号重复发送。发送和补记共用本机跨进程锁，并按帖子 ID / URL 做跨批次最终防重。
- 全局真实外发上限默认 0；遇到验证码、异常提示、评论不可见或账号风控信号：立即停止、记录并冷却账号。不得绕过验证码或频控。

## 可选：显式本机全自动模式

只有用户明确要求全自动时才配置；AI 工具不得自行替用户开启。先完成宿主 AI 或独立真实模型、账号身份、浏览器选择器和静态图上传验收：

```bash
python3 scripts/automation.py init
python3 scripts/automation.py status
python3 scripts/automation.py enable --auto-submit
python3 scripts/send_comments.py --drafts out/2026-12-04-drafts.json --mode browser --full-auto --confirm --limit 1
# 需要立即停止后续全自动运行时
python3 scripts/automation.py disable
```

`automation.local.json` 默认双开关关闭。`--full-auto` 必须与 browser 和 `--confirm` 同用；只在当前进程启用自动点击，不修改 `strategy.json` 或任何额度。系统按痛点选择评论版本，重新验证后仅自动批准本次合格草稿并记录 `auto_approve`。只发送真实采集 / 导入链接和 `openai_compatible / host_ai / human_edited` 内容；sample、synthetic fixture、模板、灰色复核、校验失败、Live Photo 一律跳过。全自动和人工模式共用发送锁、防重、身份核验、上传完成、未知结果和日报；任一风险或未知结果立即停止，不自动换号重试。

## Step 6：每日调度、总结与反馈回流

```bash
# 半自动本机每日任务：只生成草稿，状态 awaiting_review
python3 scripts/daily_job.py --collect-account main
# 已启用并验收后，才可调度全自动
python3 scripts/daily_job.py --collect-account main --full-auto --limit 1
# 默认只预览系统任务；安装需用户明确改为 install --yes
python3 scripts/schedule_local.py preview --time 09:00 --collect-account main
# 手动重建指定批次日报
python3 scripts/report.py --date 2026-12-04 --discovered out/discovered.json --drafts out/drafts.json --output out/report.md
```

每日入口使用非阻塞单实例锁、子步骤超时和本机失败通知；`.env` 只用于独立运行的本机凭据，不写入调度配置。宿主 AI 已在当前会话生成结果时，可使用 `daily_job.py --host --input data/exported_posts.json`，此时不要求 API 密钥；纯系统定时任务不能凭空获得宿主模型，需独立 API 或明确降级。状态写入 `state/daily_job_last.json` 和运行历史。退出码 `0/2/3/4/5` 分别表示正常或空结果、采集失败、发送或额度阻断、结果未知、调度配置或超时错误；AI 工具不得把非零状态当成成功。重叠任务返回 `already_running`，不得排队重跑。

日报包含发现数、入选数、独立筛选复核数、语义前置跳过数、淘汰原因、待审 / 已批准 / 确认可见数、评论与配图、异常及次日建议。「实际发送记录」按原批次列出最终状态；「当日实际发送活动」按真实操作时间列出尝试、可见、待确认、结果未知、帖子链接、账号、最终评论和图片。跨日发送或补记必须同时刷新原批次与当天日报，不能把今天发送旧草稿写回昨天。评论存活、回复、点赞等反馈由人工补入 `state/feedback.json`；没有反馈时明确写「暂无」，不伪造增长数据。

## 一键演示

```bash
python3 scripts/run_daily.py --sample --date 2026-12-04 --semantic-mode file --content-mode file
```

第二次执行应被 `state/run_dates.json` 的日期锁拦截而没有新增候选；跨日由 `seen_posts.json` 和 `post_decisions.json` 共同去重。确需重跑同一日期必须显式 `--force`；已有批准、拒绝、发送或补记状态的批次会被拒绝，纯待审批次重跑仍会覆盖审稿文件，先备份人工修改。演示数据全部为合成数据，不是小红书真实帖子。

## 账号轮换（单账号可直接运行）

账号池字段包含用途、状态、每日上限、最近活跃与健康度。`rotation.py` 在 `--account auto` 时过滤禁用、受限、冷却、额度不足和间隔不足的账号，再选择最久未使用者；一个账号正常发送但不轮换，多个账号才由发送日志驱动 A → B → A。重复登录态或作者 ID 不得组成账号池。每条草稿保存分配账号，失败不换号重试，不实现设备指纹伪装、批量注册、验证码绕过或楼中楼回复。

## 完成验收

- [ ] 同一套文件可被不同 AI 工具理解，无私有工具硬依赖
- [ ] 离线样例一键跑通，第二次运行无重复候选
- [ ] 评论无虚构体验、无未验证产品点、无夸大承诺或硬导流
- [ ] 配图在评论后决策，真实素材授权 / 隐私可追踪，无素材时不带图，不动态图静态化冒充
- [ ] 全程零真实外发，异常会停止并留下记录
- [ ] 有待审队列、日报、状态文件和已知限制
