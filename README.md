# TappReading 小红书求助帖互动 Skill

一个**工具无关、默认 dry-run** 的每日运营 SOP：筛选近 30 天牛津树阅读求助帖，生成口语化评论与合规配图，进入人工审发队列，输出每日总结。

## 设计哲学

AI 负责规模化，人负责事实、分寸与账号安全。小红书没有为本项目提供公开评论 API，因此默认不真实外发；不实现验证码绕过、设备伪装或矩阵账号风控规避。真实账号必须经过本地配置、人工审稿、指定账号和显式确认，浏览器模式默认由人最终点击发送。

## 已实现

- 两层筛选：硬门槛（相关性 / 30 天 / 商业 / 已解决 / 求助意图）+ 0-100 可解释优先级
- 新帖优先、多痛点、年龄与级别提取、同作者与相似内容去重、统一每日限流
- 每帖 3 种口吻；未验证产品卖点不进入评论；禁用词与虚构经历检查
- 按痛点生成 SVG 信息卡，真实发布前人工检查并导出 PNG
- dry-run / manual / browser 三种适配器；浏览器默认填入后由人点发送
- 本地账号池：添加、启停、健康度、每日额度、冷却期、登录态引用
- 人工审后指定账号发送：仅处理 approved 草稿，校验全局 / 账号额度与最小间隔
- 待确认队列、日报、淘汰原因、反馈回流入口
- 多账号池 schema 与策略说明，不实装矩阵轮换

## 筛选规则 v2

**第一层：硬门槛。** 牛津树相关、0～30 天、有效日期、未处理；商业帖与已解决帖分开记录；含「又 / 再次 / 还是」的复发求助不排除；必须有求助词，并含明确求助动作或问题句。

**第二层：0～100 优先级。** 只决定先审哪条，不伪装成客观质量分。

| 维度 | 上限 | 透明依据 |
|---|---:|---|
| 求助明确度 | 30 | 明确求助、痛点数、年龄与级别信息 |
| 时效 | 25 | 3 / 7 / 14 / 30 天分段，新帖优先 |
| 目标画像 | 20 | 3～10 岁、级别信息、启蒙 / 分级 / 亲子阅读场景 |
| 互动空间 | 25 | 评论数量与营销评论占领程度；缺失字段使用中性分 |

70+ 为 A，50～69 为 B，其余为 C。每个得分来源写入审稿队列和日报。痛点改为多标签；同分新帖优先；同作者每批只保留最高分帖，历史标题用 bigram + SequenceMatcher 识别相似重发；每日限流只在 `discover.py` 执行。

## 快速开始

只需 Python 3，无第三方依赖，不访问小红书，不需要账号。

```bash
git clone <your-private-repo-url>
cd tappreading-xhs-engagement
python3 scripts/run_daily.py --sample --date 2026-12-04
```

输出：

- `out/2026-12-04-review.md`：待人工确认队列
- `out/2026-12-04-report.md`：每日总结
- `out/2026-12-04-drafts.json`：三种口吻、风险检查和配图路径
- `out/cards/2026-12-04/*.svg`：自制信息卡

第二次执行新增候选应为 0，证明 `state/seen_posts.json` 去重生效。仓库内的 `examples/` 保留了首轮演示结果。

## 接入真实公开检索

本仓库不伪造实时搜索。由具备浏览器能力的任意 AI 工具读取公开搜索结果，或人工导出，再规范化为以下 JSON：

```json
[{"id":"唯一ID", "title":"标题", "content":"正文", "published_at":"2026-12-01", "author":"脱敏作者", "url":"公开链接", "comment_count":3, "marketing_comment_count":0}]
```

然后运行：

```bash
python3 scripts/run_daily.py --input data/exported_posts.json --date 2026-12-04
```

也支持样例的 `days_ago` 相对日期，便于重复演示。无法联网时走离线降级，不把样例冒充实时结果。

## 每日调度

**本机 cron**（每天 09:00，路径按实际替换）：

```cron
0 9 * * * cd /path/to/tappreading-xhs-engagement && /usr/bin/python3 scripts/run_daily.py --input data/exported_posts.json >> out/cron.log 2>&1
```

**GitHub Actions**：参考 `examples/github-actions-daily.yml`，仅运行合成样例并上传 dry-run 产物。真实公开检索需要另行接入合法数据来源与凭据管理。

**任意 AI 工具定时任务**：加载 `SKILL.md`，执行能力探测、读取配置、运行流程、返回日报；无 Python 时按同一规则产出 JSON 和 Markdown。

## 产品事实边界

当前**没有填入已验证的 TappReading 功能、授权、价格或效果**。请按 `references/product-notes.md` 完成体验，再把简短事实写入 `config/product_points.json`，同时设置 `verified: true` 并附证据路径。否则脚本只生成「可以了解、是否适合再决定」的通用建议。

现有评论用于演示生成结构，不等于最终发布文案；真实使用前必须结合具体原帖与已验证产品点人工精修。

## 测试与验收

```bash
python3 -m unittest discover -s tests -v
python3 scripts/run_daily.py --sample --date 2026-12-04
python3 scripts/run_daily.py --sample --date 2026-12-04
```

验收重点：扩展样例 18 帖，首次 8 条候选、24 条评论、8 张卡；第二名起同分新帖优先；第二次 0 新增；两次真实外发均为 0。运行产物被 `.gitignore` 排除，仓库只保留合成输入和 `examples/` 演示。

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
- 意图识别是透明规则，不是保证准确的分类模型；误筛需进入日报复核。
- SVG 卡片是配图能力演示，发布前需人工导出 PNG 并检查平台规格。
- 评论反馈由人工录入，不伪造点赞、回复、存活或转化数据。
