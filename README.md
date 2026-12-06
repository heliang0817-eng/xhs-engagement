# 小红书求助帖互动 Skill

一个**工具无关、默认 dry-run** 的每日运营 SOP：筛选近 30 天目标品类求助帖（仓库默认示例为儿童英语绘本阅读场景），生成口语化评论与合规配图，进入人工审发队列，输出每日总结。

> **这是通用框架 + 示例配置。** 仓库内的检索词表（`config/keywords.json`、`config/discovery.json`）、产品卖点（`config/product_points.json`）、评论风格语料（`config/content_strategy.json`）与品牌话术（`references/*.md`）均以「示例品牌」整理，用于跑通演示流程；正式使用前请按[自定义你的品牌](#自定义你的品牌)替换为自己的内容。账号、登录态与真实数据全部保存在被 Git 忽略的本地文件中，不会随仓库分发。

## 设计哲学

采用方案 A：AI 自动检索、筛选、生成评论、判断配图并轮换账号，人负责事实、分寸、审稿与浏览器最终点击。小红书没有为本项目提供公开评论 API，因此默认不真实外发；不实现验证码绕过、设备伪装、矩阵账号风控规避或楼中楼回复。真实账号必须经过本地配置、人工审稿和显式确认。

## 已实现

- 前置确定性分流 + 语义相关性 / 意图 / 状态 / 主次痛点 + 0-100 可解释优先级
- 字段级原文证据、年龄 / 级别引文复验、独立灰色复核队列、模型缓存与异常规则回退
- 稳定排序、重复 ID 隔离、跨作者精确去重、稳定作者相似去重、版本化跨日决策
- 情境匹配单个卖点 + 大模型生成 3 种自然口吻；原文证据、AI 腔、虚构经历、相似度检查与模板回退
- 评论生成后的自动配图决策：手机实拍动图 > 实拍照片；无匹配合规素材时不带图，不再默认生成信息卡，不支持产品截图类型
- 可选 Playwright 公开检索：`run_daily --collect` 输出统一 JSON 与采集日志，阻断时保留部分结果并降级
- 图文帖图片 OCR / 视觉理解与视频帖转写：`media_text` 与标题正文合并后统一进入语义、规则、卖点与评论链路
- dry-run / manual / browser 三种适配器；浏览器默认填入后由人点发送
- 本地账号池：添加、启停、健康度、每日额度、冷却期、登录态引用
- 人工审后 `--account auto` 自动轮换：过滤不可用账号，按最久未使用选择，每条发送前重新检查额度与间隔
- 发送状态与可见性补记：区分已提交待确认和确认可见，发送后自动刷新实际发送日报
- 待确认队列、日报、淘汰原因、反馈回流入口

## 筛选规则 v6：前置分流 + 可证语义 + 灰色复核

**先跑廉价确定性边界。** 输入类型、唯一 ID、跨日决定、内容变化、0～30 天、历史精确 / 相似重复先在 `prefilter_posts()` 处理，只有剩余帖子才调用语义模型。采集与筛选共享日期规则，支持 ISO 时间、中文日期（月日可不补零）、`12-01`、`今天 / 昨天 / 前天 / 刚刚 / N分钟前 / N小时前 / N天前 / N周前 / 一周前`；单条异常不中断整批。日报单列 `skipped_before_semantic`，避免把未调用模型的帖子误记为规则回退。

**发布日期可信度（时效硬规则）。** 发布日期按来源采集并标记 `published_at_source`：搜索卡片相对时间（`search_card`，官方渲染的帖子日期）优先，详情页 JSON-LD 仅作回退（实测其 `datePublished` 等于页面渲染时间，不可信），不再用整页正文盲猜日期。采集层无法验证日期（`unknown`）的帖子一律拒绝（`published_date_unverifiable`）；人工导入帖（无来源字段）放行但打告警。超过 `window_days`（30 天）的帖子拒绝（`outside_30_day_window`），不可重审——时效是硬边界，老帖不会因词表调整回流。

**规则回退下的意图分流。** 语义不可用时按词表分四类处理，避免一刀切误杀：

| 命中 | 处置 |
|---|---|
| 决策词（纠结 / 犹豫 / 要不要 / 选哪个 / 该不该） | 直接入选，标记 `rules_decision`——决策期家长是目标用户 |
| 明确求助（求助词 + 显式词或问句） | 入选（原有逻辑） |
| 弱求助（有问句或经验 / 教程词但缺显式求助） | 入选，标记 `weak_interest`（规则弱互动），不再复核或拒绝 |
| 求资源 / 求购（出给我 / 求音频等） | 入选，标记 `ask_resource`——求资源也是互动对象 |
| 决策词与弱商业词（闲置 / 出闲置）并存 | 直接入选，标记 `decision_weak_commercial`，评论生成时回避交易话题 |
| 语义 intent=uncertain（教程 / 经验 / 咨询类） | 入选，标记 `semantic_weak_interest`（语义弱互动） |
| 语义判定不相关（无论置信度） | 拒绝 `semantic_not_related`，不占复核池 |
| 语义置信 low（相关但质量不足） | 进 `review_queue`（`semantic_needs_review`）人工隔离 |
| 规则与语义冲突（如规则命中已解决、语义判求助） | 进 `review_queue`（`rule_semantic_conflict`） |
| 噪音词（FGO 等游戏语境）且无中文牛津树词 | 拒绝 `not_oxford_reading_tree`，防止 ORT 缩写误命中 |

**语义理解。** 模型输出相关性、意图、解决状态、多痛点与 `primary_pain_point`、年龄、级别、情境具体度、阅读场景、置信度、整体证据和字段级证据。语义结果存在时，不再要求帖子必须命中求助关键词；模型不可用或输出非法时回退到关键词规则，并在日报标注。`auto` 已配置模型但调用失败，或显式 `openai` 模式缺少配置、调用失败、输出错误时，产生的规则排除会保存 `rules_after_semantic_error` 和故障上下文，次日允许重审；`auto` 缺少模型配置时的明确规则回退，以及显式 `--semantic-mode off` 的纯规则决定保持稳定。

**证据与灰色队列。** `evidence` 和 `field_evidence` 都必须逐字摘自原文；年龄与级别还要能从对应引文中重新解析并保持一致。低置信、字段证据缺失 / 不匹配、主痛点矛盾，以及商业词或已解决规则与语义结论冲突，统一进入 `review_queue`：**不进正常入选队列、不生成评论、不形成永久排除**，次日可重审。模型 confidence 不是统计概率，也不直接生成分数。入选面保持宽口径：真实牛津树相关帖（教程、经验、记录、求资源、购买咨询）皆可入选；弱商业信号只转复核不拒判；日审限额与同作者批次限制由 `config/keywords.json` 的 `daily_review_limit`（40）与 `same_author_batch_limit`（5）控制，超限次日可重审。

**第二层：0～100 优先级。** 只决定先审哪条，不代表质量概率或采纳率。

| 维度 | 上限 | 透明依据 |
|---|---:|---|
| 求助明确度 | 30 | 明确求助、痛点数；语义模式使用情境具体度标签，规则模式使用情境关键词 |
| 时效 | 25 | 3 / 7 / 14 / 30 天分段，新帖优先 |
| 目标画像 | 20 | 当前年龄范围、级别信息、语义阅读场景；明确超出年龄或已验证级别覆盖范围时优先级封顶 C |
| 互动空间 | 25 | 评论数量与营销评论占领程度；缺失字段使用中性分并给出数据质量提醒 |

A/B/C 阈值、评分版本和完整配置快照随结果保存。`target_age_range_verified: false` 与空 `supported_book_levels` 明确表示产品覆盖范围尚待体验确认；空级别列表只把级别当作信息完整度，不宣称产品支持。每条帖子包含结构化 `score_breakdown`，各维度分数之和必须等于总分。排序依次为分数、新帖、帖子 ID，保证同分结果可复现；主痛点软配额只在同一优先级分组内调整。

**身份与去重。** 同批次重复 ID 整组进入灰色队列，不静默选一条。完全相同正文跨作者也按内容指纹去重，稳定保留新帖再按 ID 决胜；只有稳定 `author_id` 才启用同作者批次限制和历史相似判断。历史精确去重支持同 URL、同内容指纹，近似判断仍限定同作者；历史默认保留 60 天。

**跨日状态。** `state/post_decisions.json` 保存 `content_hash + config_version + scoring_version + prompt_version + semantic_model`。已入选帖正文编辑后允许重审；旧排除结果在内容或筛选版本变化后允许重算。灰色、限流、同作者批次溢出和可修正日期异常次日重审。`--force` 只撤销指定日期的决定、seen 和 history，不再清空其他日期状态；若该批次已有人工批准、人工拒绝、发送或补记记录，会拒绝强制重跑，避免覆盖状态后重复评论。纯待审批次重跑仍会覆盖当日审稿文件，使用前应备份人工修改。

## 宿主 AI 模式（推荐，无需 API 密钥）

AI 工具加载本 Skill 时，直接由当前宿主模型完成语义分析和评论生成；脚本不调用外部模型。宿主请求和结果默认保存到被 Git 忽略的 `data/host_*.local.json`。

```bash
# 0. 图文/视频媒体理解：导出请求，由当前 AI 读取图片或视频后写回
python3 scripts/host_bridge.py media --input data/exported_posts.json
#    结果写入 data/host_media.local.json，格式为 post_id -> {media_type, media_text, evidence, limitations}

# 1. 导出前置筛选后的语义请求（自动应用媒体理解文本）
python3 scripts/host_bridge.py semantic --input data/exported_posts.json
# 2. 由当前 AI 逐项执行请求中的 prompt，将 post_id -> 语义 JSON 写入：
#    data/host_semantic.local.json

# 3. 根据宿主语义结果完成筛选，导出评论请求（同样包含媒体文本）
python3 scripts/host_bridge.py comments --input data/exported_posts.json
# 4. 由当前 AI 逐项执行评论 prompt，将 post_id -> 评论 JSON 写入：
#    data/host_comments.local.json

# 5. 复验全部结果，生成审稿队列和日报；仍不真实发送
python3 scripts/run_daily.py --input data/exported_posts.json \
  --media-file data/host_media.local.json \
  --semantic-mode host --content-mode host \
  --semantic-file data/host_semantic.local.json \
  --content-file data/host_comments.local.json
```

媒体理解结果必须来自真实图片/视频；`media_text` 会进入语义 prompt、规则匹配、内容指纹、卖点路由和评论证据校验。无法读取媒体时写 `limitations`，不会把标题正文伪装成媒体内容。帖子有媒体但尚无 `media_text` 时会保留 `media_not_understood` 数据质量提醒，不阻断流程。

`host_bridge.py` 只准备请求，不写日期锁或发送状态。宿主结果必须与当前批次帖子 ID 对应，并复用原文证据、字段证据、产品点、禁用词、评论结构及相似度校验；缺失或不合格会明确记录，必要时回退模板，不能进入自动发送。`host_ai` 与仅用于离线演示的 `synthetic_fixture` 明确区分。

纯 launchd/cron 独立运行时没有宿主 AI 参与，才需要按下文可选配置 OpenAI-compatible API，或退回规则 / 模板。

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

`comment_generator.py` 先按原帖情境和明确主痛点匹配至多一个卖点，再让内容模型生成共鸣、拆解、轻建议三条评论。模型必须返回逐字 `used_evidence`；品牌只出现一次，禁止虚构经历、未支持功能、营销腔和 AI 总结腔，三条文案不得只是同义改写。不合规或风格不合格的输出会回退模板并记录。模板也使用明确主痛点、原文证据和版本相似度检查，但统一标记为 `needs_copy_edit`，不能直接与合格模型草稿一样批准或发送；必须经过人工改写和同一套单条评论复验。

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

## 评论后的真实配图决策

`image_decision.py` 在评论生成后运行，先判断当前选中评论是否用图片补充了具体产品点，再匹配本地真实素材。只保留 **手机实拍动图 `live_photo` > 手机实拍照片 `real_photo`** 两类，不支持产品截图。只共情、没有具体产品展示点的评论返回 `not_needed`；适合配图但无素材时返回 `missing_real_asset`，**不带图，也不回退生成信息卡**。

### 素材库与标签配置

1. 把真实媒体放在被 Git 忽略的 `assets/real/`。
2. 执行 `cp config/image_assets.json config/image_assets.local.json`，只在本地文件中登记素材；该文件也被 Git 忽略。
3. 在 `assets` 数组中，每张图或每组 Live Photo 登记一条：

```json
{
  "id": "follow-reading-live-01",
  "type": "live_photo",
  "source": "phone_camera",
  "still_path": "assets/real/follow-reading-live-01.heic",
  "motion_path": "assets/real/follow-reading-live-01.mov",
  "pain_points": ["follow_reading"],
  "product_point_ids": ["narration-translation-follow-reading"],
  "authorization_verified": true,
  "privacy_reviewed": true,
  "ai_generated": false,
  "enabled": true
}
```

普通实拍照片使用 `"type": "real_photo"`，只填 `still_path`，删除 `motion_path`；JPG/JPEG/PNG/WebP 可用于浏览器静态上传。Live Photo 可登记 HEIC/HEIF + MOV，始终由人工确认动态效果并上传。

| 标签 | 怎么填 |
|---|---|
| `id` | 素材唯一名称，建议「场景-类型-序号」，如 `persistence-photo-01` |
| `type` | 只能填 `live_photo` 或 `real_photo` |
| `source` | 固定填 `phone_camera`，表示手机真实拍摄 |
| `pain_points` | 复用筛选标签：`follow_reading` 不跟读、`pronunciation` 发音、`persistence` 坚持、`general` 泛阅读 |
| `product_point_ids` | 填 `config/product_points.json` 中对应卖点 ID；通用阅读场景可留 `[]`，明确不适用当前卖点的素材不会入选 |
| `authorization_verified` | 确认本人拍摄或已获授权后才填 `true` |
| `privacy_reviewed` | 确认儿童正脸、姓名、学校、定位等隐私已处理后才填 `true` |
| `ai_generated` | 真实素材固定填 `false` |
| `enabled` | 可使用时为 `true`；临时停用为 `false` |

匹配时先按「动图优先于照片」，再看当前卖点、主痛点是否精确匹配，最后按素材 ID 保证结果稳定。同批次不重复使用同一素材；审稿人切换 `selected_variant` 后重新判定。发送默认遵循 `should_attach`，可用 `--without-image` 人工覆盖为纯文字；动图不自动降级成静态图上传。

运行 `python3 scripts/validate_assets.py` 可检查重复 ID、未知痛点 / 卖点、文件路径、授权、隐私和素材类型；静态照片还会解析 JPEG/PNG/WebP 的真实内容、尺寸、文件大小和后缀一致性，伪造文件或改后缀不能入库。`usable` 才参与匹配，`disabled` 仅停用，`invalid` 必须修正；空库配置有效，但不代表具备实际带图能力。

静态图自动上传必须在校准 `image_input` 的同时校准 `image_uploaded`（上传完成元素）。脚本会在发送前再次校验媒体，核对评论框实际文本，等待附件完成，并在自动点击前再次确认文字和附件；上传超时或附件缺失会阻断，不会自动降级成纯文字。Live Photo 仍只走人工上传。

## 快速开始

需 Python ≥ 3.9（用到标准库 `zoneinfo`）。下面的合成演示零第三方依赖、不访问小红书、不需要账号；**接入真实运营前请先按「依赖分级」一节安装 Playwright**。

```bash
git clone https://github.com/heliang0817-eng/xhs-engagement.git xhs-engagement
cd xhs-engagement
python3 scripts/run_daily.py --sample --date 2026-12-04 --semantic-mode file --content-mode file
```

输出：

- `out/2026-12-04-review.md`：正常评论审稿队列 + 独立筛选复核队列（后者无评论）
- `out/2026-12-04-report.md`：每日总结
- `out/2026-12-04-drafts.json`：语义标签、匹配卖点、内容模型来源、三种口吻、逐条原文证据、风格 / 合规检查和 `image_decision` 配图决策
- `config/image_assets.json`：真实素材库；空库时明确记录缺素材并不带图，不生成 `out/cards/` 信息卡

评论生成（`comment-v3` 提示词）会根据帖子内容选择口语画像，并要求输出「原帖细节 → 困难判断 → 小动作 → 产品桥梁 → 了解理由」的结构化链路。第一人称只用于「我会先……」等个人做法，不允许 AI 编造「我家孩子用了以后……」的产品经历。人工改写后，生成时的结构化链路会标记为过时，避免审稿人误认为它与新文案同步。

第二次执行新增候选应为 0，由日期锁阻断；跨日由 `seen_posts.json` 与 `post_decisions.json` 共同去重。仓库内的 `examples/` 保留了首轮演示结果。

### 依赖分级

核心流程（筛选、评分、模板生成、dry-run、审稿、日报、178 项测试）零第三方依赖，可直接跑通；**真实运营的三个关键环节——公开检索采集、扫码登录、浏览器填入发送——全部依赖 Playwright，属于必装**：

| 级别 | 依赖 | 安装 | 影响范围 |
|---|---|---|---|
| **必装**（真实运营） | Playwright | `pip install -r requirements.txt && python3 -m playwright install chromium` | 不装则只能人工导出 JSON，无法采集、登录、发送 |
| **推荐**（视频帖运营） | imageio-ffmpeg、faster-whisper | `pip install -r requirements-optional.txt` | 不装则视频帖跳过转写并记 limitation，图文帖不受影响 |
| 可选 | HuggingFace 镜像 | 环境变量 `HF_ENDPOINT=https://hf-mirror.com` | 仅加速转写模型下载 |

所有依赖在代码中均为延迟导入，缺失时优雅降级并给出中文安装提示，不会崩溃；这是演示与测试可以在干净环境运行的设计，不代表运营可以缺依赖。

## 安装为 AI Skill

本仓库遵循 Agent Skills 规范（`SKILL.md` + frontmatter description），任何支持 Skills 的 AI 编程工具都可以加载它：

| 工具 | 安装方式 |
|---|---|
| CodeBuddy / Claude Code / 其他支持 Agent Skills 的工具 | 把仓库克隆（或复制）到该工具的 skills 目录（通常为 `~/<tool>/skills/` 或项目内 `.codebuddy/skills/`、`.claude/skills/`），工具会自动发现 `SKILL.md` |
| 任意 AI 编程助手 | 无需专门安装——克隆仓库后在对话中让 AI 阅读 `SKILL.md` 并按其中的 SOP 执行即可 |

安装后建议的第一步是运行上面的合成演示确认环境可用；接入真实账号与发送前，务必读完「平台风控与发布边界」（`references/xhs-risk-policy.md`）。

## 本地 Web UI

无需 Node.js 或额外依赖，运行 `python3 ui/serve.py`，打开 `http://127.0.0.1:8765`。包含今日工作台、帖子与筛选、评论审稿、素材库、运行与日报、账号与发送、设置七个页面。启动时优先加载 `out/` 中最新日期的真实批次（顶部徽标「真实采集数据 · 日期」），没有真实批次才回退合成演示 fixture（徽标「合成演示数据」）。页面不启动采集、不执行真实发送、不启用全自动、不安装调度；采集与发送仍由终端命令显式运行。

- **评论审稿**：编辑、版本切换、批准、拒绝通过 `/api/review` 复用 `review_queue.py` 状态机，原子写回 `*-drafts.json`，自动备份到被 Git 忽略的 `.settings-backups/`，并同步刷新审稿队列与日报；支持搜索、状态筛选、证据核对。无凭据时按设计回退规则 / 模板，草稿标为 `needs_copy_edit` 待人工改写。对 `approved` 草稿可点击「发送这条评论」（双重确认弹窗），发送后按提示人工确认可见并补记。
- **运行与日报（只读）**：读取 `state/daily_job_last.json`、`state/daily_job_runs.jsonl` 和 `out/`，展示最近一次运行的步骤与退出码、运行历史、调度状态。点击日报或审稿条目打开结构化视图：从 `*-discovered.json`、`*-drafts.json` 和 `sent_log.jsonl` 汇总 KPI、处理流水线、分层与痛点分布、淘汰原因、复核队列、发送时间线和草稿卡片；Markdown 原文折叠为附录，保留「查看原始 MD」链接。文件名经白名单校验，不接受路径穿越。
- **账号与发送（只读）**：复用 `accounts.py`、`rotation.py` 和 `send_state.py` 的脱敏结果，展示账号资格、今日额度、发送记录和全自动开关，不返回 Cookie 或作者 ID；提供账号添加、作者 ID 探测、启停与删除操作。
- **设置**：展示 7 组真实配置，开放 13 个白名单字段的受控编辑（检索词、时间窗口、每日复核上限、求助词 / 商业词、评论字数与相似度、全局外发额度、每日运转时间）。写入前做类型和范围校验，自动备份原文件，原子写回后运行全量测试，测试失败自动回滚。「每日自动发送」面板提供显式开关：默认人工手动发送，开启需二次确认并输入「开启自动发送」，关闭即时生效；修改运转时间后需在终端重新安装本机调度。账号身份、登录态和素材发布权限只读；修改配置后需重启 UI 服务生效。
- **素材库**：演示页面使用 `config/image_assets.demo.json` 中的 5 张 App Store 官方公开截图（保存在被 Git 忽略的 `assets/demo/`，因版权与体积不随仓库分发——新克隆环境素材库为空、演示批次为纯文字，功能不受影响），标记为 `official_screenshot / publishable: false / demo_only: true`，不会被 `decide_image()` 选中，发送前会被 `send_comments.py` 和全自动资格审查阻断。真实素材通过 `config/image_assets.json`（或 `image_assets.local.json`）登记。

> 全局外发额度 `daily_external_post_limit` **仓库默认 0 = 完全关闭外发**（设置页可调，范围 0～20）；额度大于 0 只放开计数限制，不等于自动发送，仍需人工审稿与 `--confirm`。

## 接入真实公开检索

`xhs_collect.py` 提供可选 Playwright 实现，读取 `config/discovery.json` 中的查询词、链接与详情选择器，输出统一帖子和采集元数据。

```bash
pip install -r requirements.txt
python3 -m playwright install chromium
python3 scripts/xhs_auth.py --account main
python3 scripts/run_daily.py --collect --collect-account main
```

**检索行为要点**：

- 双通道配额：症状长尾词（如「<品类词> 不开口」，示例词表中为绘本阅读场景）承担主要配额，泛词（「求助」「有经验的家长」）捞漏；通道间随机休眠 20–40 秒
- 时间对齐：实测 web 端搜索页只有「全部/图文/视频/用户」tab 且忽略 `sort=time` 参数，因此完全依赖卡片相对时间预筛——`parse_card_age_days` 统一解析各种格式（今天 / N天前 / MM-DD / YYYY-MM-DD 等），超过 `card_max_age_days`（默认 35 天）的卡片直接跳过详情页；`config.search_sort_tab_latest` 保留为将来可用的排序 tab 扩展点
- 字段采集：标题正文优先读详情页 DOM（SSR meta 仅回退）；发布日期按 `search_card > json_ld > detail_page` 来源优先级采集并标记来源；作者主页链接提取稳定作者 ID，用于去重和限流，缺失时保留数据质量提醒
- 媒体保留：区分 `media_type: image|video`，保留 `image_urls`、`video_url`、`frame_urls` 和尽力下载的 `local_media_paths`（被 Git 忽略的 `state/media/`），供宿主 AI 做媒体理解；每帖记录 `sort_tab` 与卡片预筛统计便于词库效果归因
- 边界：不自动登录、不绕过验证码；可复用账号所有者通过 `xhs_auth.py` 保存的登录态

**本地视频理解（A+B 方案，全本地零 API 成本）**：`video_understanding.py` 对已下载的视频帖执行两条确定性管道——ffmpeg 提取音轨 → faster-whisper 本地转写口播文本（中文，int8 CPU）；ffmpeg 均匀采样关键帧（默认 6 张）供宿主 AI 读画面。结果按帖 ID 缓存到 `state/media/<id>/understanding/`，重跑跳过已处理帖（`--force` 重算）。`host_bridge.py media` 阶段自动把转写文本与关键帧注入宿主 AI 请求；转写为空或失败记 limitation（`speech_transcription_empty` / `speech_transcription_failed`），绝不假装理解。

采集结果为被 Git 忽略的 `data/collected_posts.json`，检索状态、错误和警告保存在 `data/collected_posts.meta.json`。状态区分 `completed / completed_partial / failed / blocked`：0 帖且存在无链接警告或详情错误时判定失败，生成失败日报、以非零状态退出且不写成功日期锁，可修正后当天重试；有部分结果时继续处理并保留异常。也可由具备浏览器能力的任意 AI 工具读取公开搜索结果，或人工导出为以下 JSON：

```json
[{"id":"唯一ID", "title":"标题", "content":"正文", "published_at":"2026-12-01", "author_id":"平台稳定作者ID", "author":"脱敏作者", "url":"公开链接", "comment_count":3, "marketing_comment_count":0}]
```

然后运行：

```bash
python3 scripts/run_daily.py --input data/exported_posts.json --date 2026-12-04
```

支持 ISO 日期时间、中文完整或无年份日期、`今天 / 昨天 / 前天 / 刚刚 / N分钟前 / N小时前 / N天前 / N周前 / 一周前`；样例还可用 `days_ago`。`published_at` 优先于 `days_ago`，带时区时间按 `Asia/Shanghai` 归一化。评论数支持数字、数字字符串和 `1.2万`；非法评论数按缺失处理并告警，不中断整批。无法联网时走离线降级，不把样例冒充实时结果。

## 每日调度

`daily_job.py` 是本机统一入口：单实例非阻塞锁、每步超时、失败通知、机器可读状态和日报刷新。半自动只生成草稿并标记 `awaiting_review`；全自动必须已完成本机启用：

```bash
# 合成演示，不真实发送
python3 scripts/daily_job.py --sample
# 真实采集与草稿；也可用 --input data/exported_posts.json
python3 scripts/daily_job.py --collect-account main
# 已完成真实验收后，显式全自动执行
python3 scripts/daily_job.py --collect-account main --full-auto --limit 1
# macOS 默认只预览 launchd 配置（时间取 automation.local.json 的 daily_run_time，默认 09:00），不写系统任务
python3 scripts/schedule_local.py preview --collect-account main
# 全自动调度预览；确认后可把 preview 改为 install 并加 --yes
python3 scripts/schedule_local.py preview --collect-account main --full-auto
python3 scripts/schedule_local.py status
```

macOS 安装使用 launchd，`RunAtLoad=false`，不会在保存配置后立即运行；其他系统用 `preview` 生成 cron。安装或卸载必须显式 `--yes`。每日运转时间在设置页或 `automation.py enable --time HH:MM` 修改后，需要重新 `preview` 并 `install --yes` 才会生效。模型凭据放项目 `.env`，由每日入口加载，不写入 plist 或 cron；状态保存在 `state/daily_job_last.json` 和 `daily_job_runs.jsonl`，日志与锁均被 Git 忽略。macOS 使用系统通知，其他有 `notify-send` 的环境也会发送本机失败提醒。

退出码：`0` 正常、无合格草稿或上一轮仍在运行；`2` 采集失败；`3` 发送、额度或认证阻断；`4` 提交结果未知，必须人工核验；`5` 调度、配置或超时错误。发送 CLI 也遵循同一约定。重叠任务直接记录 `already_running`，不会排队后重复执行。

**GitHub Actions**：`examples/github-actions-daily.yml` 仍只运行合成样例并上传 dry-run 产物，不保存真实小红书登录态，不替代本机真实任务。任意 AI 工具加载 `SKILL.md` 后调用同一本机入口，不自行创建另一套发送逻辑。

## 产品事实边界

`config/product_points.json` 以示例品牌整理了 7 个功能卖点和 1 个体验型卖点，包含适用场景、证据、可用句式和禁用表述，作为卖点结构示范。`verified: true` 表示来源已经核查，不等于已亲测或普遍有效。完成情境路由后卖点已启用：每条评论最多匹配一个卖点，没有匹配项才使用通用建议。字段与体验边界见 `references/product-notes.md`。

现有评论用于演示生成结构，不等于最终发布文案；真实使用前必须结合具体原帖与已验证产品点人工精修。

## 自定义你的品牌

仓库附带的示例配置让你开箱即可跑通全流程；接入自己的品牌时，按此清单替换（所有文件均可复制为 `*.local.json` 覆盖版，`.local` 文件已被 Git 忽略，不会误传你的真实词表）：

| 文件 | 内容 | 替换要点 |
|---|---|---|
| `config/discovery.json` | 检索词与采集通道 | 换成你的品类长尾症状词 + 泛词双通道 |
| `config/keywords.json` | 求助/决策/商业/噪音词表、评分参数 | 换成你品类的语言习惯 |
| `config/product_points.json` | 产品卖点（证据、句式、禁用表述） | 换成你的产品功能与已核实证据 |
| `config/content_strategy.json` | 评论风格语料（4 口语画像 × 3 层次） | 换成你的品牌真实评论风格范例 |
| `references/brand-voice.md` | 品牌声音与话术边界 | 换成你的品牌语气规范 |
| `references/product-notes.md` | 产品事实与体验边界 | 换成你的产品事实核查记录 |
| `config/image_assets.json` | 真实配图素材登记 | 登记你自己实拍且授权可发的素材 |

替换完成后运行 `python3 -m unittest discover -s tests` 确认基础管线仍然通过（测试不依赖示例词表内容，只依赖结构）。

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

验收要点：

- 扩展样例 18 帖，规则与语义 fixture 两种模式均生成 8 条候选、24 条评论；第二次运行 0 新增；真实外发均为 0；空素材库下 8 条均给出配图建议但不实际带图
- 语义 fixture 演示中过期与未来日期 2 帖在模型调用前跳过，灰色队列为 0；专门反例验证灰色样本不会进入候选
- **178 项测试**覆盖（按模块归纳）：
  - 筛选与语义：作者 ID、相对日期解析、不可验证日期拒绝、决策帖规则入选、弱互动入选、游戏噪音拒绝、不相关语义拒绝、低置信隔离、超 30 天窗口拒绝、规则语义冲突、字段证据与年龄 / 级别一致性、稳定排序、模型异常回退、版本重审、跨日重审
  - 评论与卖点：卖点来源与情境路由、原文证据与自然度、模板待改写、人工改写复验、标签驱动评论
  - 采集与媒体：采集完整 / 部分 / 失败状态、失败日报与日期锁、检索 URL / 日期解析与风险阻断、图文 / 视频媒体理解、媒体文本进入语义 / 规则 / 评论、本地视频转写与关键帧（静音降级 / 缓存 / 依赖缺失报错）
  - 发送与账号：A/B/A 账号轮换、单账号不轮换、重复登录态 / 作者 ID 冲突、账号身份与登录失效检查、认证失败恢复、点击异常恢复、跨批次防重、未确认提交额度、重复批准阻断、实际发送日报、全自动开关与留痕、稳定退出码、单实例重叠退出、失败通知
  - 素材与 UI：真实素材授权 / 隐私 / 文件 / 标签校验、动图优先、批内去重、无素材不带图、动图禁止静默静态化、上传完成等待、评论填入核对、UI 只读接口的脱敏与路径穿越防护、报告结构化渲染、设置白名单编辑的校验 / 备份 / 回滚与脱敏

运行产物被 `.gitignore` 排除，仓库只保留合成输入和 `examples/` 演示。

## 账号配置与选账号发送

完整发送状态机、闸门规则与 UI 发送路径见 `SKILL.md`（Step 4～5、账号轮换与全自动模式章节）；本节只列最常用命令。账号元数据和登录态都只保存在本地，`config/accounts.local.json` 与 `secrets/` 已被 Git 忽略。

```bash
# 1. 一个账号即可运行；添加后默认 disabled，不购买或批量注册账号
python3 scripts/accounts.py init
python3 scripts/accounts.py add --id main --label 主账号 --daily-limit 1
# 需要多账号轮换（LRU 自动交替、各自额度）时，再添加更多账号
# python3 scripts/accounts.py add --id second --label 备用账号 --daily-limit 1
python3 scripts/accounts.py list
python3 scripts/accounts.py status

# 2. 账号所有者扫码保存登录态；进入自己主页后保存稳定作者 ID
python3 scripts/xhs_auth.py --account main
# 有第二个账号时再单独扫码，不能共用登录态或作者 ID
# python3 scripts/xhs_auth.py --account second

# 3. 人工审稿：选择第 2 个评论版本并批准
python3 scripts/review_queue.py --input out/2026-12-04-drafts.json --output out/review.md --draft-id draft-demo-001 --select-variant 2 --approve
# 模板草稿先人工改写并给出逐字原文证据，再显式批准
python3 scripts/review_queue.py --input out/2026-12-04-drafts.json --output out/review.md --draft-id draft-demo-002 --edit-comment "改写后的完整评论" --evidence "原帖中的逐字证据"
python3 scripts/review_queue.py --input out/2026-12-04-drafts.json --output out/review.md --draft-id draft-demo-002 --approve
# 不合适的草稿明确拒绝并保留原因；旧用法 --approve 草稿ID 仍兼容
python3 scripts/review_queue.py --input out/2026-12-04-drafts.json --output out/review.md --draft-id draft-demo-003 --reject --reason "语境不适合"

# 4. auto 选号演练；只处理 approved，单次默认 1 条，不外发
python3 scripts/send_comments.py --drafts out/2026-12-04-drafts.json --account auto --mode dry_run

# 5. 真实浏览器填入并人工点击后，按实际情况补记可见性
python3 scripts/send_status.py --drafts out/2026-12-04-drafts.json --draft-id draft-demo-001 --status confirmed_posted
```

dry-run 选号演练会按真实发送口径检查账号可用性；没有可用账号时，汇总中的 `simulation_warnings` 会说明演示账号并非真实可用账号。真实发送记录会固化所选版本、口语画像、逐字证据和回应链路；人工补记不会抹掉此前真实发生的提交尝试。

`run_daily.py` 只负责采集、筛选和生成 dry-run 草稿；真实发送统一使用 `send_comments.py`，不再从每日入口重复触发。发送和补记通过 `state/send.lock` 串行执行，并按帖子 ID / URL 检查跨批次发送历史。点击前会保存 `sending / submitting`，点击后异常保存为 `submission_unknown` 并禁止自动重试；必须先人工核验原帖，再补记 `confirmed_posted` 或 `comment_invisible`。未确认提交不能直接改回 `approved`，也不能通过补记换号。

确认真实发送前仍需：启用账号、账号所有者确认平台与广告合规、确认 `daily_external_post_limit` 大于 0（仓库默认 0 = 关闭外发，需在设置页显式放开）、校准浏览器选择器，并加 `--confirm`。账号必须登记 `xhs_author_id`，同时校准 `current_account_profile`；进入帖子前会检查登录有效性和当前账号身份，`auth_expired` 或 `account_identity_mismatch` 会停用对应账号并停止本批，修复后原草稿可重新批准，不能换号重试同一帖。是否带图默认遵循草稿的 `image_decision.should_attach`，不再需要 `--with-image`；可加 `--without-image` 改为纯文字。动图走人工上传。默认 `auto_submit: false`，脚本只填入内容，由你在浏览器里检查后点击发送。终端输入 `posted` 只记为待确认，输入 `visible` 才记为确认可见；之后也可用 `send_status.py` 补记 `confirmed_posted / comment_invisible / send_failed / approved`。出现验证码、风险提示或操作频繁即停并冷却账号。

## 真实账号发布边界

`daily_external_post_limit` 仓库默认 0（完全关闭外发），可在设置页受控编辑（范围 0～20）；设为 0 时 browser 模式即使配置账号也会被拦截。额度大于 0 只是放开计数限制，不代表自动发送：全自动开关、自动提交仍关闭，仍需人工审稿、`--confirm` 与浏览器人工点击。浏览器发送层是**未实测的可选实现**：小红书页面结构可能变化，必须先用账号所有者的账号校准选择器、低频单条验证，不能把 dry-run 成功当成真实发送已验证。评论是否实际可见需人工复核，反馈写入日报。

## 多账号轮换

`rotation.py` 在 `--account auto` 下过滤禁用、受限、冷却、额度不足和最小间隔未满足的账号，再选择最久未发送者；发送日志驱动后续 A → B → A 轮换。只有一个账号时会正常选择该账号，但 `accounts.py status` 和发送输出明确显示 `single_account_no_rotation`，不会伪造第二个账号。两个账号若误配相同登录态或作者 ID，会被判定配置冲突，不能组成轮换池。每次人工批准、账号分配和发布结果均留痕，同一帖失败不换号重试。默认真实外发额度仍为 0，不实现设备指纹伪装、批量注册、验证码绕过或楼中楼回复。

### 可选本机全自动模式

默认人工审发不变。只有用户明确要求全自动后，才在本机创建并启用独立开关：

```bash
python3 scripts/automation.py init
python3 scripts/automation.py status
# 显式允许自动点击；不会修改每日额度，真实执行仍需 --full-auto --confirm
python3 scripts/automation.py enable --auto-submit
python3 scripts/send_comments.py --drafts out/2026-12-04-drafts.json --mode browser --full-auto --confirm --limit 1
# 立即停止后续全自动执行
python3 scripts/automation.py disable
```

`config/automation.local.json` 被 Git 忽略，默认 `enabled=false`、`auto_submit=false`，即默认人工手动发送；`daily_run_time` 为每日运转时间（默认 09:00）。设置页「每日自动发送」面板提供显式开关：开启需要弹窗确认并输入「开启自动发送」，开启后每日按设定时间自动审稿并自动发送通过全部校验的评论，关闭立即恢复人工手动发送；写入与配置编辑共用备份、全量测试和失败回滚链路。全自动只接受真实采集或人工导入的小红书链接，以及 `openai_compatible / host_ai / human_edited` 内容；合成 fixture、样例、模板、灰色复核、事实或评论校验失败、Live Photo 均跳过。系统按痛点选择共鸣 / 拆解 / 轻建议版，记录 `auto_approve` 审核历史，再复用同一发送状态机。`--full-auto` 仅本次进程覆盖 `auto_submit=true`，不改 `strategy.json`，也不放开账号或全局额度。安装本机调度仍需终端 `preview` 确认后 `install --yes`。

## 已知限制

- 已包含可选公开页面采集器，搜索链接、JSON-LD 发布时间与图片选择器已在单帖只读验收中校准；视频选择器仍需更多真实视频帖验证。登录态由账号所有者扫码保存，不进入 Git，阻断时必须人工导出降级。
- 浏览器发送层未实测，选择器需按当前页面校准；默认填入后人工点发送。
- 本机 launchd/cron 配置生成、安装和卸载能力已实现，但当前项目没有安装或启动系统任务；真实任务需在完成单账号低频实测后由用户显式安装。
- 语义 fixture 是人工编写的合成测试数据，不是模型实测；真实模型效果必须用人工标注集另行评估。
- 规则与语义都可能误筛；低置信和证据异常进入人工复核，模型 confidence 不视为真实概率。
- 当前仓库没有真实照片或动图，空素材库只会给出配图建议，不会实际带图；`make_card.py` 与旧 SVG 仅保留为历史演示，不进入每日流程。
- 手机实拍动图需人工确认平台实际支持的格式和动态效果；系统不会把 Live Photo 静默转成静态图后宣称已发动图。
- 评论反馈由人工录入，不伪造点赞、回复、存活或转化数据。
