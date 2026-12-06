const state = {
  data: null,
  demoAssets: null,
  ops: null,
  accounts: null,
  report: null,
  reportFilter: 'all',
  reportFile: null,
  settings: null,
  settingsDraft: {},
  settingsEditing: false,
  reportVariant: {},
  view: 'dashboard',
  selectedPostId: null,
  selectedDraftId: null,
  selectedVariants: {},
  draftStatus: {},
  dirtyVariants: {},
  filter: 'all',
  query: '',
  editing: false,
};
const labels = {
  selected: '已入选', manual_review: '待复核', rejected: '已排除',
  follow_reading: '跟读困难', pronunciation: '发音困难', persistence: '坚持困难', general: '泛阅读',
  reading_help: '阅读求助', purchase: '购买咨询', sharing: '经验分享', commercial: '商业推广', uncertain: '不确定',
  open: '问题待解决', resolved: '已解决', reopened: '问题反复',
  parent_child_reading: '亲子阅读', graded_reading: '分级阅读', english_reading: '英语启蒙', other: '其他',
  resonance: '共鸣回应', breakdown: '情境拆解', light_suggestion: '轻量建议',
  weak_help_intent_review: '弱求助 · 待人工复核', ask_resource_review: '求资源 · 待人工复核',
  commercial_decision_review: '弱商业决策帖 · 待人工复核', published_date_unverifiable: '发布日期不可验证',
  outside_30_day_window: '超 30 天时效窗口', rules_decision: '规则识别 · 决策期家长',
  semantic_weak_interest: '语义弱互动 · 教程/经验/咨询', weak_interest: '规则弱互动 · 问句/经验',
  ask_resource: '求资源 · 视为互动', semantic_not_related: '语义高置信不相关', semantic_needs_review: '语义待复核',
};
const styleNames = ['共鸣回应', '情境拆解', '轻量建议'];
const $ = (selector) => document.querySelector(selector);
const esc = (value) => String(value ?? '').replace(/[&<>'"]/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[char]));
async function postJson(url, payload, failLabel) {
  try {
    const response = await fetch(url, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok || !result.ok) throw new Error(result.error || `HTTP ${response.status}`);
    return result;
  } catch (error) {
    toast(failLabel + '：' + error.message);
    return null;
  }
}
function metricGrid(entries, label) {
  return `<section class="metric-grid" aria-label="${esc(label)}">${entries.map(([name, value, note, mark]) => `<article class="metric"><div class="metric-top"><span>${esc(name)}</span><span class="metric-mark">${esc(mark)}</span></div><div class="metric-value">${esc(value)}</div><div class="metric-note">${esc(note)}</div></article>`).join('')}</section>`;
}
const toast = (message) => {
  const el = $('#toast');
  el.textContent = message;
  el.classList.add('show');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.classList.remove('show'), 2800);
};
const fallbackCopy = (value, done) => {
  const input = document.createElement('textarea');
  input.value = value;
  input.style.position = 'fixed';
  input.style.opacity = '0';
  document.body.appendChild(input);
  input.select();
  try { document.execCommand('copy'); done(); } catch { toast('复制失败，请手动选择命令'); }
  input.remove();
};
const allPosts = () => [
  ...state.data.selected.map(item => ({...item, disposition: 'selected'})),
  ...state.data.review_queue.map(item => ({...item, disposition: 'manual_review'})),
  ...state.data.rejected.map(item => ({...item, disposition: 'rejected'})),
];
const currentPost = () => allPosts().find(item => item.id === state.selectedPostId) || state.data.selected[0];
const currentDraft = () => state.data.drafts.find(item => item.id === state.selectedDraftId) || state.data.drafts[0];
const variantIndex = (draft) => state.selectedVariants[draft.id] ?? draft.selected_variant ?? 0;
const statusTag = (status, context = 'post') => {
  const type = status === 'selected' || status === 'approved' ? '' : status === 'manual_review' || status === 'pending_review' ? 'amber' : status === 'rejected' ? 'red' : 'neutral';
  const text = status === 'approved' ? '已批准' : status === 'rejected_local' || (context === 'draft' && status === 'rejected') ? '审稿已拒绝' : labels[status] || (status === 'pending_review' ? '待审核' : status);
  return `<span class="tag ${type}">${esc(text)}</span>`;
};
function validationChecks(variant, draft, dirty) {
  const flags = [...(variant.violations || []), ...(variant.style_flags || [])];
  const copyFlags = draft.risk_checks?.copy_edit_flags || [];
  const brandCount = (String(variant.text || '').match(/TappReading/g) || []).length;
  const pending = (label) => ({ label, status: dirty ? 'pending' : 'fail', text: dirty ? '修改后未复验' : '未通过' });
  return [
    !variant.used_evidence?.length || flags.some(flag => flag.includes('evidence')) ? pending('原文证据逐字匹配') : { label: '原文证据逐字匹配', status: 'pass', text: '生成时已通过' },
    brandCount !== 1 ? pending('品牌仅出现一次') : { label: '品牌仅出现一次', status: 'pass', text: '生成时已通过' },
    flags.some(flag => /violation|tone|claim|hype|forbidden/.test(flag)) ? pending('禁用表述与 AI 腔') : { label: '禁用表述与 AI 腔', status: 'pass', text: '生成时已通过' },
    copyFlags.some(flag => flag.includes('similar')) || copyFlags.some(flag => flag.includes('copy_edit')) ? {
      label: '三条相似度', status: draft.status === 'needs_copy_edit' ? 'pending' : 'fail',
      text: draft.status === 'needs_copy_edit' ? '模板待人工改写' : '未通过',
    } : { label: '三条相似度', status: 'pass', text: '生成时已通过' },
  ];
}
function highlight(text, evidence = []) {
  let result = esc(text);
  evidence.filter(Boolean).sort((a,b) => b.length-a.length).forEach(value => {
    const safe = esc(value);
    if (safe && result.includes(safe)) result = result.replace(safe, `<mark>${safe}</mark>`);
  });
  return result;
}
function setView(view, label) {
  state.view = view;
  document.querySelectorAll('.nav-item[data-view]').forEach(button => button.classList.toggle('active', button.dataset.view === view));
  $('#current-page').textContent = label || {dashboard:'今日工作台',posts:'帖子与筛选',review:'评论审稿',assets:'素材库',runs:'运行与日报',accounts:'账号与发送',report:'报告查看',settings:'设置'}[view];
  history.replaceState(null, '', `#${view}`);
  render();
  $('#app').focus({preventScroll:true});
}
function heading(eyebrow, title, description, actions = '') {
  return `<div class="page-heading"><div><p class="eyebrow">${esc(eyebrow)}</p><h1>${esc(title)}</h1><p>${esc(description)}</p></div><div class="heading-actions">${actions}</div></div>`;
}
function renderDashboard() {
  const data = state.data;
  const real = data.synthetic === false;
  const batch = state.batch?.batch || {};
  const collection = batch.collection_metadata || data.collection_metadata || {};
  const semantic = batch.semantic_metadata || data.semantic_metadata || {};
  const content = batch.content_metadata || data.content_metadata || {};
  const collected = collection.collected_count ?? (real ? allPosts().length : 18);
  const queries = (collection.queries || []).length;
  const pending = data.drafts.filter(d => (state.draftStatus[d.id] || d.status) === 'pending_review').length;
  const approved = data.drafts.filter(d => (state.draftStatus[d.id] || d.status) === 'approved').length;
  const copyEdit = data.drafts.filter(d => (state.draftStatus[d.id] || d.status) === 'needs_copy_edit').length;
  const external = state.accounts?.summary?.external_today ?? 0;
  const auto = state.settings?.auto_send_enabled;
  const sourceNote = real ? (queries ? `来自 ${queries} 个真实检索词` : '来自本机真实批次') : '来自 6 个合成搜索场景';
  const semanticNote = real
    ? `语义 ${semantic.semantic_count ?? 0} · 规则回退 ${semantic.fallback_count ?? 0}`
    : '合成演示 fixture';
  const contentNote = real
    ? `模型 ${content.generated_count ?? 0} · 模板回退 ${content.fallback_count ?? 0}`
    : '合成演示 fixture';
  const steps = [
    ['✓','采集完成',`${collected} 条${real?'真实':'演示'}帖`,'done'],
    ['✓','语义筛选',`${data.selected.length} 条入选`,'done'],
    ['✓','评论生成',`${data.drafts.length} 条草稿`,'done'],
    ['4','人工审稿',`${pending} 条待审 · ${copyEdit} 条待改写`,'current'],
    ['5','确认发送',external ? `${external} 条已确认外发` : '尚未开始',''],
  ];
  return `${heading(`${esc(data.date || '')} · ${real ? '真实采集批次' : '演示批次'}`,'早上好，今天从理解家长开始。','先读原帖，再看评论。每一次互动都应该有具体依据。','<button class="button secondary" data-soon="采集由本机 run_daily.py 执行；请查看运行与日报页的命令">导入帖子</button><button class="button" data-view="review">继续审稿 <span>→</span></button>')}
  ${metricGrid([
      ['采集帖子',collected,sourceNote,'▤'],
      ['优先候选',data.selected.length,`${data.review_queue.length} 条进入独立复核`,'↗'],
      ['待审评论',pending,approved ? `${approved} 条已批准 · ${copyEdit} 条待改写`:`${copyEdit} 条待人工改写`,'✓'],
      ['确认发送',external,`全局外发额度 ${data.daily_external_post_limit ?? 0} 条 · 需人工确认`,'◎'],
    ], '今日批次统计')}
  <div class="dashboard-grid">
    <div class="side-stack">
      <section class="panel">
        <div class="panel-header"><div><h2>今日互动流程</h2><small>自动处理信息，人来把握分寸</small></div><span class="tag amber">等待人工审稿</span></div>
        <div class="flow">${steps.map(([number,title,note,status]) => `<div class="flow-step ${status}"><span class="flow-dot">${number}</span><strong>${title}</strong><small>${note}</small></div>`).join('')}</div>
        <div class="flow-note">本机脚本负责确定性校验。${real ? `本次采集状态 ${esc(collection.status || 'completed')}${collection.warnings?.length ? ` · ${collection.warnings.length} 条检索告警` : ''}。` : '这是合成演示批次。'}真实发送前仍需人工批准和浏览器确认。</div>
      </section>
      <section class="panel">
        <div class="panel-header"><h2>优先审稿队列</h2><button class="text-button" data-view="review">查看全部 →</button></div>
        <div class="review-list">${data.drafts.slice(0,4).map((draft,index) => `<div class="review-row"><span class="review-index">0${index+1}</span><div class="review-info"><strong>${esc(draft.post_title)}</strong><small>${labels[draft.pain_point]} · ${draft.analysis_basis?.child_age ? draft.analysis_basis.child_age+' 岁 · ':''}${draft.variants.length} 个版本</small></div>${statusTag(state.draftStatus[draft.id] || draft.status)}<button class="text-button" data-open-draft="${esc(draft.id)}">审阅</button></div>`).join('')}</div>
      </section>
    </div>
    <div class="side-stack">
      <section class="panel safety-card"><h2>当前安全边界</h2>
        <div class="safety-row"><span>运行模式</span><strong>${auto ? '每日自动发送' : '人工审发'}</strong></div>
        <div class="safety-row"><span>语义来源</span><strong>${esc(semanticNote)}</strong></div>
        <div class="safety-row"><span>评论来源</span><strong>${esc(contentNote)}</strong></div>
        <div class="safety-row"><span>账号池</span><strong>${(state.accounts?.summary?.eligible ?? 0)} 个可用 · ${(state.accounts?.summary?.accounts ?? 0)} 个配置</strong></div>
        <div class="safety-row"><span>真实外发额度</span><strong>${data.daily_external_post_limit} 条</strong></div>
      </section>
      <aside class="notice"><strong>${real ? '审稿操作写入真实批次' : '原型中的操作不会写入批次'}</strong><p>${real ? '编辑、批准、拒绝会写回本机 out/ 草稿文件并记录审核历史；已批准草稿可在本页点击发送（双重确认），发送后仍需你在小红书确认可见。' : '批准、拒绝和编辑仅用于验证交互。'}</p></aside>
    </div>
  </div>`;
}
function safeExternalUrl(value, image = false) {
  try {
    const url = new URL(value);
    if (url.protocol !== 'https:') return null;
    if (!image && !['www.xiaohongshu.com','xiaohongshu.com'].includes(url.hostname)) return null;
    return url.href;
  } catch { return null; }
}
function originalLink(post) {
  const url = safeExternalUrl(post.url || post.canonical_url);
  if (url) return `<a class="original-link" href="${esc(url)}" target="_blank" rel="noopener noreferrer">在小红书查看完整原帖 <span>↗</span></a>`;
  return '<span class="original-link disabled">合成样例无真实原帖链接</span>';
}
function compactOriginalLink(post) {
  const url = safeExternalUrl(post.url || post.canonical_url);
  if (url) return `<a class="post-link" data-original-link href="${esc(url)}" target="_blank" rel="noopener noreferrer" aria-label="打开原帖：${esc(post.title)}">原帖 ↗</a>`;
  return '<button class="post-link unavailable" data-soon="这是合成样例，没有可打开的真实小红书原帖">原帖不可用</button>';
}
function originalMedia(post) {
  const images = (post.image_urls || []).map(value => safeExternalUrl(value, true)).filter(Boolean).slice(0,9);
  if (images.length) return `<div class="note-gallery count-${Math.min(images.length,3)}">${images.map((url,index) => `<div class="note-image"><img src="${esc(url)}" alt="原帖图片 ${index+1}" loading="lazy" referrerpolicy="no-referrer"><span class="image-fallback">图片暂时无法加载，可通过原帖链接查看</span></div>`).join('')}</div><div class="media-caption">共采集到 ${images.length} 张帖子图片 · 如显示不完整可打开原帖核对</div>${originalLink(post)}`;
  return `<div class="media-unavailable"><span class="media-symbol">图</span><div><strong>未采集到帖子图片</strong><p>可能是纯文字帖，也可能是页面结构尚未校准；不作猜测，请通过原帖核对。</p></div></div>${originalLink(post)}`;
}
function demoImageUrl(decision) {
  const matched = state.demoAssets?.assets?.find(asset => asset.id === decision.asset_id);
  return matched?.still_url || `/assets/demo/${decision.image_path ? decision.image_path.split('/').pop() : ''}`;
}
function authorLine(post) {
  const initial = (post.author && post.author !== 'unknown') ? [...post.author][0] : '匿';
  return `<div class="note-author"><span class="note-avatar">${esc(initial)}</span><div><strong>${esc(post.author || '作者待核验')}</strong><small>${esc(post.published_at || '发布日期待核验')} · ${post.comment_count ?? '—'} 条评论</small></div></div>`;
}
function scoreBreakdown(post) {
  const entries = Object.entries(post.score_breakdown || {});
  if (!entries.length) return '<p class="metric-note">该帖子未进入正常候选，不计算评论优先级。</p>';
  const names = {clarity:'求助明确度',freshness:'时效',fit:'目标画像',opportunity:'互动空间'};
  return `<div class="score-bars">${entries.map(([key,item]) => `<div class="score-line"><span>${names[key]||key}</span><div class="bar"><i style="width:${Math.round(item.score/item.max*100)}%"></i></div><span>${item.score}/${item.max}</span></div>`).join('')}</div>`;
}
function postDetail(post) {
  if (!post) return '';
  const basis = post.analysis_basis || {};
  const evidence = basis.evidence || post.evidence || [];
  return `<aside class="post-detail"><div class="detail-cover"><div class="detail-top">${statusTag(post.disposition)}<span class="metric-note">${esc(post.published_at || '日期待核验')}</span></div>${authorLine(post)}<div class="note-heading">${esc(post.title)}</div><p>${highlight(post.content,evidence)}</p></div>
  <section class="detail-section"><h3>帖子图片</h3>${originalMedia(post)}</section>
  <section class="detail-section"><h3>语义理解</h3><div class="semantic-grid"><div><small>主要痛点</small><strong>${esc(labels[post.pain_point] || post.pain_point || '待判断')}</strong></div><div><small>阅读意图</small><strong>${esc(labels[post.intent] || post.intent || '待判断')}</strong></div><div><small>解决状态</small><strong>${esc(labels[post.resolution_status] || post.resolution_status || '待判断')}</strong></div><div><small>阅读场景</small><strong>${esc(labels[post.reading_scene] || post.reading_scene || '未标注')}</strong></div></div></section>
  ${evidence.length ? `<section class="detail-section"><h3>原文证据</h3>${evidence.slice(0,3).map(value => `<div class="evidence">“${esc(value)}”</div>`).join('')}</section>`:''}
  <section class="detail-section"><h3>优先级依据</h3>${scoreBreakdown(post)}</section>
  ${post.reason ? `<section class="detail-section"><h3>${post.disposition === 'selected' ? '筛选说明' : '处理原因'}</h3><p class="metric-note">${esc(post.detail || post.reason)}</p></section>`:''}
  </aside>`;
}
function filteredPosts() {
  return allPosts().filter(post => {
    const statusMatch = state.filter === 'all' || post.disposition === state.filter;
    const text = `${post.title||''} ${post.content||''}`.toLowerCase();
    return statusMatch && text.includes(state.query.toLowerCase());
  });
}
function postRows() {
  const posts = filteredPosts();
  if (!posts.length) return '<tr><td colspan="4"><div class="empty-filter">没有符合当前条件的帖子</div></td></tr>';
  return posts.map(post => `<tr data-post-id="${esc(post.id)}" class="${post.id===state.selectedPostId?'selected':''}"><td class="post-title-cell"><strong>${esc(post.title)}</strong><small>${esc(post.pain_point ? (labels[post.pain_point]||post.pain_point) : '待语义复核')} · ${esc(post.author||'匿名')} · ${compactOriginalLink(post)}</small></td><td>${statusTag(post.disposition)}</td><td><span class="score">${post.priority_score ?? '—'}</span>${post.priority_score != null?'<small> / 100</small>':''}</td><td><span class="tag neutral">${esc(post.priority_band || '复核')}</span></td></tr>`).join('');
}
function renderPosts() {
  if (!state.selectedPostId) state.selectedPostId = state.data.selected[0]?.id;
  return `${heading('发现与理解','帖子与筛选','不只展示结论，也保留判断过程、原文证据和淘汰原因。','<button class="button secondary" data-soon="当前展示的是固定的合成演示批次">批次：2026-12-04⌄</button>')}
  <div class="filters"><label class="search"><input id="post-search" value="${esc(state.query)}" placeholder="搜索标题或正文" aria-label="搜索帖子"></label><select id="status-filter" aria-label="筛选状态"><option value="all">全部状态</option><option value="selected" ${state.filter==='selected'?'selected':''}>已入选</option><option value="manual_review" ${state.filter==='manual_review'?'selected':''}>待复核</option><option value="rejected" ${state.filter==='rejected'?'selected':''}>已排除</option></select><span class="metric-note" id="filter-count">${filteredPosts().length} 条结果</span></div>
  <div class="posts-layout"><section class="table-wrap"><table class="post-table"><thead><tr><th style="width:48%">帖子</th><th style="width:20%">筛选状态</th><th style="width:17%">优先级</th><th>分层</th></tr></thead><tbody id="post-rows">${postRows()}</tbody></table></section><div id="post-detail">${postDetail(currentPost())}</div></div>`;
}
function renderReview() {
  const data = state.data;
  if (!state.selectedDraftId) state.selectedDraftId = data.drafts[0]?.id;
  const draft = currentDraft();
  if (!draft) return '<div class="empty-filter">当前没有评论草稿</div>';
  const post = data.selected.find(item => item.id === draft.post_id) || {};
  const index = variantIndex(draft);
  const variant = draft.variants[index];
  const status = state.draftStatus[draft.id] || draft.status;
  const dirty = Boolean(state.dirtyVariants[`${draft.id}:${index}`]);
  const checks = validationChecks(variant, draft, dirty);
  const real = data.synthetic === false;
  const sourceLabel = real
    ? (draft.content_generation?.source === 'human_edited' ? '人工改写' : labels[draft.content_generation?.source] || draft.content_generation?.source || '规则/模板生成')
    : '合成评论';
  const versionNote = real ? (draft.content_generation?.prompt_version || '模板版本') : draft.content_generation.prompt_version;
  return `${heading('有依据地回应','评论审稿','对照原帖、证据与产品事实，选择最自然的一种回应。',`<button class="button secondary" data-soon="${real ? `审核历史 ${draft.review_history?.length || 0} 条` : '历史版本将在接入真实审稿接口后显示'}">审核历史</button>`)}
  <div class="review-workspace">
    <aside class="draft-queue"><div class="workspace-head"><h2>审稿队列</h2><span>${data.drafts.length} 条</span></div>${data.drafts.map((item,i) => `<button class="draft-item ${item.id===draft.id?'active':''}" data-draft-id="${esc(item.id)}"><div class="draft-item-top"><small>0${i+1} · ${labels[item.pain_point]}</small>${statusTag(state.draftStatus[item.id] || item.status, 'draft')}</div><strong>${esc(item.post_title)}</strong><small>${item.priority_score} 分 · ${item.variants.length} 个版本</small></button>`).join('')}</aside>
    <article class="original-post"><div class="workspace-head"><h2>原帖与分析依据</h2><span>${real ? '真实采集帖' : '合成样例'}</span></div><div class="original-content">${authorLine(post)}<div class="note-heading">${esc(post.title)}</div><p>${highlight(post.content,(variant.used_evidence||[]).concat(post.analysis_basis?.evidence||[]))}</p>${originalMedia(post)}</div>
    <section class="original-section"><h3>本条评论引用的原文</h3>${variant.used_evidence.map(value => `<div class="quote">“${esc(value)}”</div>`).join('')}</section>
    <section class="original-section"><h3>语义判断</h3><div class="fact-row"><span>主要困难</span><strong>${labels[draft.pain_point]}</strong></div><div class="fact-row"><span>求助状态</span><strong>${labels[draft.resolution_status]}</strong></div><div class="fact-row"><span>分析来源</span><strong>${real ? (labels[draft.analysis_source] || draft.analysis_source || '规则回退') : '合成语义 fixture'}</strong></div><div class="fact-row"><span>置信度</span><strong>${draft.analysis_basis?.confidence === 'high' ? '高' : '待复核'}</strong></div></section></article>
    <section class="comment-editor"><div class="variant-tabs">${draft.variants.map((item,i) => `<button class="variant-tab ${i===index?'active':''}" data-variant="${i}">${styleNames[i] || '版本 '+(i+1)}</button>`).join('')}</div>
    <div class="comment-body"><div class="source-note"><span class="tag neutral">${esc(sourceLabel)} · ${esc(versionNote)} · 口语画像 ${esc(variant.voice || draft.voice_profile || '未标注')}</span><button class="text-button" data-action="toggle-edit">${state.editing?'取消编辑':'编辑评论'}</button></div>
    <div class="comment-card">${state.editing?`<textarea id="comment-textarea" aria-label="编辑评论">${esc(variant.text)}</textarea><button class="text-button" data-action="save-edit">${real?'保存并复验':'仅在原型中暂存'}</button>`:`<p>${esc(variant.text)}</p>`}<div class="comment-foot"><span>自然口语 · 单段回应</span><span>${variant.text.length} 字</span></div></div>
    <div class="check-grid">${checks.map(check => `<div class="check-item ${check.status}"><span>${check.status === 'pass' ? '✓' : '·'}</span>${check.label}：${check.text}</div>`).join('')}</div>
    ${variant.addressed_detail ? `<div class="conversion-chain ${variant.conversion_fields_stale?'stale':''}"><strong>回应链路${variant.conversion_fields_stale?'（改写前生成依据，仅供参考）':''}</strong><ol><li>具体细节：${esc(variant.addressed_detail)}</li><li>困难判断：${esc(variant.diagnosis||'未标注')}</li><li>小动作：${esc(variant.micro_action||'未标注')}</li><li>产品桥梁：${esc(variant.product_bridge||'未标注')}</li><li>了解理由：${esc(variant.interest_hook||'未标注')}</li></ol></div>`:''}
    <div class="product-fact"><strong>产品事实 · ${esc(draft.product_point?.name || '无匹配卖点 · 仅通用了解建议')}</strong><small>仅使用已验证且启用的事实；不代表亲测或效果承诺。</small></div>
    ${draft.demo_image_decision ? `<div class="demo-attachment"><img src="${esc(demoImageUrl(draft.demo_image_decision))}" alt="${esc(draft.demo_image_decision.label || '演示配图')}"><div><strong>已自动附加演示配图 · 不可发布</strong><p>${esc(draft.demo_image_decision.label)} · ${esc(draft.demo_image_decision.asset_id)}</p><small>${draft.demo_image_decision.match_type === 'exact_point_and_pain' ? '该图片与当前痛点及产品卖点匹配；' : '通用演示参考，不代表评论中的具体功能；'}来自 App Store 官方截图，仅用于预览，发送时会被阻断。</small></div></div>` : ''}
    <div class="image-note"><span>i</span><span>${esc(draft.image_note)}</span></div>
    <div class="review-actions"><button class="button danger small" data-action="reject" ${!['pending_review','needs_copy_edit'].includes(status)?'disabled':''}>拒绝</button><div>${status==='approved'?`<span class="approved-stamp">✓ 已批准</span><button class="button small" data-action="ui-send">📤 发送这条评论</button>`:status==='posted'?'<span class="approved-stamp">✓ 已发送并确认可见</span>':status==='submitted_unverified'?`<span class="tag amber">已点击发送，待确认可见</span><button class="button small" data-action="ui-confirm-visible">✓ 我已看到评论（确认可见）</button><button class="button danger small" data-action="ui-confirm-invisible">评论不可见</button>`:status==='send_failed'||status==='filled_not_posted'||status==='sending'?`<span class="tag red">上次发送未完成（${esc(status)}）</span><button class="button secondary small" data-action="ui-retry">恢复为可发送</button>`:`<button class="button secondary small" data-action="next-draft">下一条</button><button class="button small" data-action="approve" ${status!=='pending_review'||dirty?'disabled':''}>${dirty?'需复验后批准':'批准这条评论'}</button>`}<button class="button small" data-action="send-demo">${real?'发送说明':'发送演示'}</button></div></div></div></section>
  </div><p class="prototype-note">${real ? '真实批次 · 编辑、批准与拒绝写入本机 out/ 草稿文件；发送需二次确认，点击后浏览器自动填入并提交，可见性仍需你在小红书确认' : '交互原型 · 编辑、批准与拒绝只保留在当前页面，不改变任何真实批次状态'}</p>`;
}
function renderAssets() {
  const config = state.demoAssets || { assets: [], notice: '' };
  return `${heading('本地演示素材','素材库','使用官方公开截图核对产品功能与展示方式，不参与真实发送。','<span class="tag amber">仅本机演示 · 不可发布</span>')}
  <aside class="demo-banner"><strong>隔离说明</strong><p>${esc(config.notice || '演示素材不会进入真实发送候选。')}</p></aside>
  <div class="demo-asset-grid">${config.assets.map(asset => `<article class="demo-asset-card"><div class="demo-asset-thumb"><img src="${esc(asset.still_url)}" alt="${esc(asset.label)}" loading="lazy"><span class="demo-badge">官方截图</span></div><div class="demo-asset-body"><strong>${esc(asset.label)}</strong><small>${esc(asset.id)}</small><div class="demo-tags">${(asset.pain_points || []).map(value => `<span class="tag neutral">${esc(labels[value] || value)}</span>`).join('')}${(asset.product_point_ids || []).map(value => `<span class="tag">${esc(value)}</span>`).join('')}</div><div class="demo-actions"><a class="text-button" href="${esc(asset.source_page)}" target="_blank" rel="noopener noreferrer">查看官方来源</a><button class="text-button" data-soon="官方截图只能用于本地演示；真实发送请使用手机实拍素材">不可用于发布</button></div></div></article>`).join('')}</div>
  <p class="prototype-note">${config.assets.length} 张演示素材 · 发布状态始终为 false · 不会被 decide_image() 选中</p>`;
}
const boolTag = (value, yes = '是', no = '否') => `<span class="tag ${value ? '' : 'neutral'}">${value ? yes : no}</span>`;
const statusTone = (status) => {
  if (!status) return 'neutral';
  if (['completed', 'awaiting_review', 'confirmed_posted'].includes(status)) return '';
  if (['running', 'submitted_unverified_requires_confirmation'].includes(status)) return 'amber';
  return /failed|blocked|timeout|unknown|error/.test(status) ? 'red' : 'neutral';
};
const formatTime = (value) => value ? String(value).replace('T', ' ').slice(0, 19) : '—';
function commandList(commands) {
  return (commands || []).map(item => `<div class="cmd-item"><div><strong>${esc(item.label)}</strong><code>${esc(item.command)}</code></div><button class="text-button" data-copy="${esc(item.command)}">复制</button></div>`).join('');
}
function renderRuns() {
  const ops = state.ops || {};
  const last = ops.last || {};
  const runs = ops.runs || [];
  const reports = ops.reports || [];
  const steps = last.steps || [];
  const status = last.status || '尚无运行记录';
  const metrics = [
    ['最近状态', status, last.date ? `${last.date} · ${last.mode === 'full_auto' ? '全自动' : '草稿模式'}` : '本地尚无每日任务记录', '◷'],
    ['运行记录', runs.length, `${(ops.run_dates || []).length} 个日期已生成批次`, '↗'],
    ['报告文件', reports.length, '日报与审稿队列', '▤'],
    ['本机调度', ops.schedule?.installed ? '已安装' : '未安装', '仅本机预览，不自动安装', '设'],
  ];
  return `${heading('本机执行记录', '运行与日报', '查看每日任务状态、步骤结果和已生成报告。本页只读，执行请在终端完成。', '<span class="tag amber">只读 · 不触发运行</span>')}
  <section class="metric-grid" aria-label="运行概况">${metricGrid(metrics, '运行概况')}</section>
  <div class="ops-grid">
    <section class="panel">
      <div class="panel-header"><div><h2>最近一次运行</h2><small>${esc(formatTime(last.started_at))} 开始 · ${esc(formatTime(last.finished_at))} 结束</small></div><span class="tag ${statusTone(status)}">${esc(status)}</span></div>
      ${last.date ? `<div class="fact-row"><span>批次日期</span><strong>${esc(last.date)}</strong></div><div class="fact-row"><span>退出码</span><strong>${esc(last.exit_code ?? '—')}</strong></div>${last.error ? `<div class="notice"><strong>错误</strong><p>${esc(last.error)}</p></div>` : ''}` : '<div class="empty-filter">还没有运行记录。可在下方复制命令，在终端执行一次每日任务。</div>'}
      ${steps.length ? `<div class="ops-steps">${steps.map(step => `<div class="ops-step"><div class="ops-step-top"><strong>${esc(step.name)}</strong><span class="tag ${step.exit_code ? 'red' : ''}">${step.timed_out ? '超时' : `exit ${step.exit_code}`}</span></div><code>${esc((step.command || []).join(' '))}</code>${step.payload ? `<small>${esc(Object.entries(step.payload).slice(0,4).map(([key,value]) => `${key}=${typeof value === 'object' ? JSON.stringify(value).slice(0,60) : value}`).join(' · '))}</small>` : ''}</div>`).join('')}</div>` : ''}
    </section>
    <section class="panel">
      <div class="panel-header"><div><h2>运行历史</h2><small>最近 ${runs.length} 条</small></div></div>
      ${runs.length ? `<div class="table-wrap"><table class="post-table"><thead><tr><th>日期</th><th>状态</th><th>模式</th><th>退出码</th></tr></thead><tbody>${runs.map(run => `<tr><td>${esc(run.date || '—')}</td><td><span class="tag ${statusTone(run.status)}">${esc(run.status || '—')}</span></td><td>${esc(run.mode === 'full_auto' ? '全自动' : '草稿模式')}</td><td>${esc(run.exit_code ?? '—')}</td></tr>`).join('')}</tbody></table></div>` : '<div class="empty-filter">尚无历史记录</div>'}
    </section>
  </div>
  <section class="panel ops-panel">
    <div class="panel-header"><div><h2>日报与审稿文件</h2><small>点击查看本机生成的 Markdown</small></div><span class="tag neutral">${reports.length} 个文件</span></div>
    ${reports.length ? `<div class="report-list">${reports.map(report => `<a class="report-row" href="${esc(report.url)}" data-report-file="${esc(report.name)}"><span class="tag ${report.kind === 'report' ? '' : 'amber'}">${report.kind === 'report' ? '日报' : '审稿'}</span><strong>${esc(report.date)} · ${esc(report.kind)}</strong><small>${esc(report.name)} · ${report.size} B</small><span>界面查看 ↗</span></a>`).join('')}</div>` : '<div class="empty-filter">尚无报告文件</div>'}
  </section>
  <section class="panel ops-panel">
    <div class="panel-header"><div><h2>常用命令</h2><small>复制后在终端执行；UI 不会替你运行</small></div></div>
    ${commandList(ops.commands)}
    <div class="flow-note">调度状态仅检查本机 plist 是否存在；安装或卸载需由 schedule_local.py 显式确认，本页不提供该操作。</div>
  </section>
  <p class="prototype-note">数据来自本机状态文件与 out/ 目录 · 本页不启动任何任务</p>`;
}
function renderAccounts() {
  const acc = state.accounts || {};
  const pool = acc.pool || {};
  const summary = acc.summary || {};
  const strategy = acc.strategy || {};
  const automation = acc.automation || {};
  const records = acc.send_records || [];
  const accounts = acc.accounts || [];
  const limit = Number(strategy.daily_external_post_limit ?? 0);
  const blocked = limit === 0;
  const metrics = [
    ['可用账号', `${summary.eligible ?? 0}/${summary.accounts ?? 0}`, `${pool.mode || '—'} · ${pool.warning || '无额外警告'}`, '◎'],
    ['今日尝试', summary.attempts_today ?? 0, `真实外发 ${summary.external_today ?? 0} 条`, '↗'],
    ['待确认', summary.pending_confirmation ?? 0, '需人工核验原帖可见性', '?'],
    ['全自动开关', automation.enabled ? '已启用' : '关闭', `auto_submit ${automation.auto_submit ? '已启用' : '关闭'}`, '设'],
  ];
  return `${heading('账号与发送状态', '账号与发送', '展示脱敏后的账号资格、额度与发送记录；添加账号、登记身份、启停与额度可在本页配置，登录态仍需本人扫码。', '<button class="button small" data-account-action="add">＋ 添加账号</button>')}
  <section class="metric-grid" aria-label="账号概况">${metricGrid(metrics, '账号概况')}</section>
  <div class="ops-grid">
    <section class="panel">
      <div class="panel-header"><div><h2>账号池</h2><small>${esc(acc.date || '')} · 账号配置仅本机可见</small></div><span class="tag ${pool.mode === 'no_available_account' ? 'amber' : ''}">${esc(pool.mode || '—')}</span></div>
      ${accounts.length ? `<div class="table-wrap"><table class="post-table"><thead><tr><th>账号</th><th>资格</th><th>今日额度</th><th>身份与登录</th><th>操作</th></tr></thead><tbody>${accounts.map(item => {
        const actions = [];
        actions.push(`<button class="text-button" data-account-action="toggle" data-id="${esc(item.id)}" data-enabled="${item.enabled ? '0' : '1'}">${item.enabled ? '停用' : '启用'}</button>`);
        actions.push(`<button class="text-button" data-account-action="limit" data-id="${esc(item.id)}" data-current="${esc(item.daily_limit)}">改额度</button>`);
        if (!item.identity_configured) actions.push(`<button class="text-button" data-account-action="detect" data-id="${esc(item.id)}" ${item.login_state_configured ? '' : 'disabled'}>探测身份</button>`);
        actions.push(`<button class="text-button" data-account-action="remove" data-id="${esc(item.id)}">删除</button>`);
        const hint = item.enabled || item.identity_configured ? '' : (item.login_state_configured ? `<div class="flow-note">已扫码登录？点「探测身份」登记作者 ID 后启用。</div>` : `<div class="flow-note">终端运行 <code>python3 scripts/xhs_auth.py --account ${esc(item.id)}</code> 扫码登录后，点「探测身份」→「启用」。</div>`);
        return `<tr><td><strong>${esc(item.label || item.id)}</strong><small>${esc(item.id)}</small></td><td>${boolTag(item.enabled, '已启用', '已停用')}<small>${esc(item.health || 'unknown')}</small></td><td>${esc(item.remaining)}/${esc(item.daily_limit)}<small>已尝试 ${esc(item.attempts_today)} · 已发 ${esc(item.sent_today)}</small></td><td>${boolTag(item.identity_configured, '身份已登记', '身份未登记')} ${boolTag(item.login_state_configured, '有登录态', '无登录态')}</td><td><div class="review-actions">${actions.join('')}</div>${hint}</td></tr>`;
      }).join('')}</tbody></table></div>` : '<div class="empty-filter">尚未配置账号；点右上「＋ 添加账号」创建</div>'}
      <div class="fact-row"><span>已配置 / 已启用</span><strong>${esc(pool.configured_accounts ?? 0)} / ${esc(pool.enabled_accounts ?? 0)}</strong></div>
      <div class="fact-row"><span>可轮换</span><strong>${pool.rotation_available ? '是' : '否'}</strong></div>
      ${Object.entries(pool.configuration_warnings || {}).map(([id,list]) => `<div class="notice"><strong>${esc(id)}</strong><p>${esc(list.join('、'))}</p></div>`).join('')}
    </section>
    <section class="panel safety-card">
      <h2>发送安全边界</h2>
      <div class="fact-row"><span>全自动配置</span><strong>${automation.configured ? '已创建' : '未创建'}</strong></div>
      <div class="fact-row"><span>enabled</span><strong>${automation.enabled ? 'true' : 'false'}</strong></div>
      <div class="fact-row"><span>auto_submit</span><strong>${automation.auto_submit ? 'true' : 'false'}</strong></div>
      <div class="fact-row"><span>全局外发额度</span><strong>${esc(strategy.daily_external_post_limit ?? 0)} 条</strong></div>
      <div class="fact-row"><span>最短发送间隔</span><strong>${esc(strategy.minimum_interval_minutes ?? 0)} 分钟</strong></div>
      <div class="fact-row"><span>浏览器自动点击</span><strong>${strategy.browser_auto_submit ? '开启' : '关闭'}</strong></div>
      ${blocked ? '<div class="notice"><strong>全局外发额度为 0</strong><p>当前配置不允许任何真实外发；本页不提供发送按钮。</p></div>' : `<div class="notice"><strong>额度已开放：${limit} 条/日</strong><p>仍需人工审稿、终端显式确认与浏览器点击；本页不提供发送按钮，也不启用全自动。</p></div>`}
      <div class="flow-note">发送与补记在审稿页完成；账号的添加、身份登记、启停与额度在本页配置，登录态必须由本人在终端扫码（UI 不代登录）。</div>
    </section>
  </div>
  <section class="panel ops-panel">
    <div class="panel-header"><div><h2>发送记录</h2><small>最近 ${records.length} 条 · 已脱敏，不含评论正文</small></div></div>
    ${records.length ? `<div class="table-wrap"><table class="post-table"><thead><tr><th>时间</th><th>草稿 / 账号</th><th>状态</th><th>外发</th><th>点击</th></tr></thead><tbody>${records.map(record => `<tr><td>${esc(formatTime(record.timestamp))}</td><td><strong>${esc(record.draft_id || '—')}</strong><small>${esc(record.account_id || '—')} · ${esc(record.mode || '—')}</small></td><td><span class="tag ${statusTone(record.status)}">${esc(record.status || '—')}</span></td><td>${boolTag(record.external_posted, '已外发', '未外发')}</td><td>${boolTag(record.submission_attempted, '已点击', '未点击')}</td></tr>`).join('')}</tbody></table></div>` : '<div class="empty-filter">尚无发送记录</div>'}
  </section>
  <section class="panel ops-panel">
    <div class="panel-header"><div><h2>常用命令</h2><small>复制后在终端执行；UI 不会替你运行</small></div></div>
    ${commandList(acc.commands)}
  </section>
  <p class="prototype-note">账号字段已脱敏 · 不读取或展示 secrets/ 中的登录态内容</p>`;
}
const mdInline = (text) => esc(text).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
async function openReport(name) {
  try {
    const response = await fetch('/api/report?file=' + encodeURIComponent(name));
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    state.report = await response.json();
    state.reportFile = name;
    state.reportFilter = 'all';
    setView('report', state.report.kind === 'review' ? '审稿报告' : '每日日报');
  } catch (error) {
    toast('无法读取报告：' + error.message);
  }
}
const reportLabels = {
  follow_reading:'跟读困难', pronunciation:'发音困难', persistence:'坚持困难', general:'泛阅读',
  pending_review:'待审核', needs_copy_edit:'待改写', approved:'已批准', rejected:'已拒绝',
  blocked:'已阻断', posted:'已发布', A:'A 优先', B:'B 优先', C:'C 优先',
  excluded_commercial:'商业推广排除', outside_30_day_window:'超出 30 天窗口',
  weak_help_intent:'求助意图弱', daily_review_limit:'每日上限',
  excluded_resolved:'已解决排除', not_oxford_reading_tree:'非牛津树主题',
  same_author_batch:'同作者限流', duplicate_id_batch:'重复 ID 隔离',
  rule_semantic_conflict:'规则语义冲突', semantic_needs_review:'语义需复核',
  semantic:'语义分析', rules:'规则判定', 'rules_after_semantic_error':'语义故障回退',
};
const reportTone = (status) => {
  if (['approved','posted','completed'].includes(status)) return '';
  if (['pending_review','needs_copy_edit','submitted_unverified'].includes(status)) return 'amber';
  if (['rejected','blocked','send_failed','submission_unknown'].includes(status)) return 'red';
  return 'neutral';
};
function barList(counts, labelMap = {}) {
  const entries = Object.entries(counts || {});
  if (!entries.length) return '<div class="empty-filter">无数据</div>';
  const max = Math.max(...entries.map(([, value]) => value), 1);
  return `<div class="bar-list">${entries.map(([key, value]) => `<div class="bar-row"><span>${esc(labelMap[key] || key)}</span><div class="track"><i style="width:${Math.round(value / max * 100)}%"></i></div><strong>${value}</strong></div>`).join('')}</div>`;
}
function mdAppendix(report) {
  const body = report.blocks.map(block => {
    if (block.type === 'heading') {
      const tag = `h${Math.min(block.level + 1, 4)}`;
      return `<${tag}>${mdInline(block.text)}</${tag}>`;
    }
    if (block.type === 'quote') return `<blockquote>${mdInline(block.text)}</blockquote>`;
    if (block.type === 'item') return `<div class="md-item" style="margin-left:${block.depth * 18}px">${mdInline(block.text)}</div>`;
    return `<p>${mdInline(block.text)}</p>`;
  }).join('');
  return `<details class="md-appendix"><summary>Markdown 原文附录 · ${report.blocks.length} 个内容块</summary><div class="md-view">${body}</div></details>`;
}
function renderDailyReport(report, actions) {
  const view = report.view || {};
  const versions = view.versions || {};
  const notes = view.notes || [];
  const records = view.send_records || [];
  const queue = view.review_queue || [];
  return `<div class="report-page">${heading('每日总结', report.date, '由 discovered、drafts 与 sent_log 汇总；原始 Markdown 保留在附录。', actions)}
  <section class="metric-grid" aria-label="日报概览">${metricGrid((view.kpis || []).map(item => [item.label, item.value, item.note, '▤']), '日报概览')}</section>
  <section class="panel report-panel">
    <div class="panel-header"><div><h2>处理流水线</h2><small>评分 ${esc(versions.scoring)} · 配置 ${esc(versions.config)} · 语义提示词 ${esc(versions.prompt)}</small></div><span class="tag neutral">确定性边界先于模型</span></div>
    <div class="pipeline-grid">${(view.pipeline || []).map(item => `<div class="pipeline-cell"><span>${esc(item.label)}</span><strong>${esc(item.value)}<small>${esc(item.suffix)}</small></strong><p>${esc(item.note)}</p></div>`).join('')}</div>
    ${notes.map(note => `<div class="notice ${note.tone === 'neutral' ? 'neutral' : ''}"><p>${esc(note.text)}</p></div>`).join('')}
  </section>
  <div class="ops-grid">
    <section class="panel"><div class="panel-header"><h2>优先级分层</h2><small>仅用于排序，不代表质量概率</small></div>${barList(view.bands, reportLabels)}</section>
    <section class="panel"><div class="panel-header"><h2>痛点分布</h2><small>来自已入选草稿</small></div>${barList(view.pains, reportLabels)}</section>
  </div>
  <div class="ops-grid">
    <section class="panel"><div class="panel-header"><h2>淘汰原因</h2><small>前置边界与规则排除</small></div>${barList(view.rejections, reportLabels)}</section>
    <section class="panel"><div class="panel-header"><h2>筛选复核队列</h2><small>${queue.length} 条 · 未生成评论</small></div>${queue.length ? `<div class="mini-list">${queue.slice(0,8).map(item => `<div class="mini-row"><span class="tag amber">${esc(item.reason)}</span><div><strong>${esc(item.id)}</strong><small>${esc(item.detail || '')}</small></div></div>`).join('')}</div>` : '<div class="empty-filter">当日无复核条目</div>'}</section>
  </div>
  <section class="panel report-panel">
    <div class="panel-header"><div><h2>草稿状态</h2><small>共 ${(view.drafts || []).length} 条</small></div><span class="tag amber">需人工审发</span></div>
    ${barList(view.statuses, reportLabels)}
    <div class="draft-mini-grid">${(view.drafts || []).slice(0,6).map(item => `<div class="draft-mini"><div><strong>${esc(item.post_title)}</strong><small>${esc(reportLabels[item.pain_point] || item.pain_point)} · ${esc(item.priority_band)} · ${item.priority_score ?? '—'} 分</small></div><span class="tag ${reportTone(item.status)}">${esc(reportLabels[item.status] || item.status)}</span></div>`).join('')}</div>
  </section>
  <section class="panel report-panel">
    <div class="panel-header"><div><h2>实际发送记录</h2><small>外发以 sent_log 最新状态为准</small></div><span class="tag ${records.length ? '' : 'neutral'}">${records.length} 条</span></div>
    ${records.length ? `<div class="timeline">${records.map(item => `<div class="timeline-row"><span class="timeline-dot"></span><div><strong>${esc(item.post_title)}</strong><p>${esc(item.comment)}</p><small>${esc(formatTime(item.timestamp))} · ${esc(item.account_id)} · ${esc(item.status)} · 证据 ${(item.used_evidence || []).join(' / ') || '未记录'}</small></div></div>`).join('')}</div>` : '<div class="empty-compact">当天没有真实发送记录；dry-run 与人工批准不计为外发</div>'}
  </section>
  ${mdAppendix(report)}
  <p class="prototype-note">数据来自 out/${esc(report.name)} 对应的 JSON 源文件 · 本页只读</p></div>`;
}
function renderReviewReport(report, actions) {
  const view = report.view || {};
  const drafts = view.drafts || [];
  const statusCounts = view.statuses || {};
  const filter = state.reportFilter || 'all';
  const shown = filter === 'all' ? drafts : drafts.filter(item => item.status === filter);
  return `<div class="report-page">${heading('审稿队列', report.date, '逐条查看三个版本、原文证据与产品事实；批准和改写仍需在终端按现有流程执行。', actions)}
  <section class="metric-grid" aria-label="审稿概览">${metricGrid((view.review_kpis || []).map(item => [item.label, item.value, item.note, '✓']), '审稿概览')}</section>
  <section class="panel report-panel">
    <div class="panel-header"><div><h2>队列状态</h2><small>点击状态筛选草稿</small></div><span class="tag amber">${drafts.length} 条草稿</span></div>
    ${Object.keys(statusCounts).length > 1 ? `<div class="filter-row"><button class="chip ${filter === 'all' ? 'active' : ''}" data-report-filter="all">全部 ${drafts.length}</button>${Object.entries(statusCounts).map(([key,value]) => `<button class="chip ${filter === key ? 'active' : ''}" data-report-filter="${esc(key)}">${esc(reportLabels[key] || key)} ${value}</button>`).join('')}</div>` : `<div class="queue-summary">全部 ${drafts.length} 条草稿处于「${esc(reportLabels[Object.keys(statusCounts)[0]] || Object.keys(statusCounts)[0] || '未知')}」状态</div>`}
  </section>
  <div class="report-draft-grid">${shown.length ? shown.map((item, index) => {
    const key = `${report.name}:${item.id}`;
    const selected = state.reportVariant[key] ?? item.selected_variant ?? 0;
    const variant = item.variants[selected] || item.variants[0] || {};
    const basis = item.analysis_basis || {};
    return `<article class="report-draft">
      <div class="report-draft-head"><span class="review-index">${String(index + 1).padStart(2,'0')}</span><div><strong>${esc(item.post_title)}</strong><small>${esc(reportLabels[item.pain_point] || item.pain_point)} · ${esc(reportLabels[item.priority_band] || item.priority_band)} · ${item.priority_score ?? '—'} 分 · ${esc(reportLabels[item.analysis_source] || item.analysis_source || '规则')}</small></div><span class="tag ${reportTone(item.status)}">${esc(reportLabels[item.status] || item.status)}</span></div>
      <div class="variant-tabs">${item.variants.map((candidate, i) => `<button class="variant-tab ${i === selected ? 'active' : ''}" data-report-variant="${esc(key)}:${i}">${styleNames[i] || esc(candidate.style)}</button>`).join('')}</div>
      <p class="report-comment">${esc(variant.text || '未生成评论')}</p>
      <div class="evidence-line"><strong>回应原文</strong>${(variant.used_evidence || []).length ? (variant.used_evidence || []).map(value => `<span class="evidence">“${esc(value)}”</span>`).join('') : '<span class="tag neutral">模板回退，无逐字引用</span>'}</div>
      ${variant.addressed_detail ? `<div class="conversion-summary"><div><span>回应细节</span><strong>${esc(variant.addressed_detail)}</strong></div><div><span>可执行小动作</span><strong>${esc(variant.micro_action || '—')}</strong></div><div><span>产品桥梁</span><strong>${esc(variant.product_bridge || '—')}</strong></div></div>` : ''}
      <div class="report-fact"><span>判断依据</span><strong>${esc(basis.reason || '未记录')}</strong></div>
      <div class="report-fact"><span>原文证据</span><strong>${esc((basis.evidence || []).slice(0,3).join(' / ') || '无')}</strong></div>
      <div class="report-fact"><span>产品卖点</span><strong>${esc((item.product_point || {}).name || '无匹配卖点')}</strong></div>
      <div class="report-fact"><span>配图</span><strong>${esc(item.image_summary || '未评估')}</strong></div>
      ${(item.risk_checks || {}).copy_edit_flags?.length ? `<div class="notice"><p>${esc(item.risk_checks.copy_edit_flags.join('、'))}</p></div>` : ''}
    </article>`;
  }).join('') : '<div class="empty-filter">当前状态下没有草稿</div>'}</div>
  ${mdAppendix(report)}
  <p class="prototype-note">草稿内容来自 out/${esc(report.name)} 对应的 JSON · 本页不批准、不发送、不改写文件</p></div>`;
}
function renderReportView() {
  const report = state.report;
  if (!report) {
    return `${heading('报告查看', '报告查看', '从「运行与日报」选择一份日报或审稿队列。', '<button class="button secondary small" data-view="runs">返回运行与日报</button>')}<div class="empty-filter">尚未选择报告</div>`;
  }
  const actions = `<a class="button secondary small" href="${esc(report.raw_url)}" target="_blank" rel="noopener noreferrer">查看原始 MD ↗</a><button class="button secondary small" data-view="runs">返回运行与日报</button>`;
  return report.kind === 'review' ? renderReviewReport(report, actions) : renderDailyReport(report, actions);
}
function settingsValue(item) {
  if (!state.settingsEditing || !item.editable) {
    if (item.kind === 'chips') {
      const values = Array.isArray(item.value) ? item.value : [];
      return values.length
        ? `<div class="settings-chips">${values.map(value => `<span class="chip-static">${esc(value)}</span>`).join('')}</div>`
        : '<span class="tag neutral">无</span>';
    }
    const toneClass = item.tone ? ` setting-${item.tone}` : '';
    return `<strong class="${toneClass}">${esc(item.value)}</strong>`;
  }
  const label = item.label;
  const draft = state.settingsDraft[label];
  if (item.edit_kind === 'string_list') {
    const lines = Array.isArray(draft) ? draft.join('\n') : '';
    return `<textarea class="settings-input" rows="3" data-settings-field="${esc(label)}" aria-label="${esc(label)}">${esc(lines)}</textarea><small class="settings-hint">每行一项 · 最多 ${item.max} 项 · 每项不超过 ${item.max_item_chars} 字</small>`;
  }
  if (item.edit_kind === 'time') {
    return `<input class="settings-input short" type="time" value="${esc(draft)}" data-settings-field="${esc(label)}" aria-label="${esc(label)}"><small class="settings-hint">本机时间 HH:MM；修改后需在终端重新安装本机调度</small>`;
  }
  const step = item.edit_kind === 'float' ? '0.01' : '1';
  return `<input class="settings-input short" type="number" step="${step}" min="${item.min}" max="${item.max}" value="${esc(draft)}" data-settings-field="${esc(label)}" aria-label="${esc(label)}"><small class="settings-hint">${item.min} ～ ${item.max}</small>`;
}
function settingsEditableItems() {
  return (state.settings?.sections || []).flatMap(section => section.items || []).filter(item => item.editable);
}
function resetSettingsDraft() {
  const draft = {};
  settingsEditableItems().forEach(item => { draft[item.label] = item.edit_value; });
  state.settingsDraft = draft;
}
function collectSettingsPatch() {
  const patch = {};
  const errors = [];
  for (const item of settingsEditableItems()) {
    const field = document.querySelector(`[data-settings-field="${CSS.escape(item.label)}"]`);
    if (!field) continue;
    const raw = field.value.trim();
    let value;
    if (item.edit_kind === 'string_list') {
      value = raw.split('\n').map(line => line.trim()).filter(Boolean);
      if (value.length < item.min || value.length > item.max) errors.push(`${item.label} 需 ${item.min}～${item.max} 项`);
      if (value.some(line => line.length > item.max_item_chars)) errors.push(`${item.label} 单项不能超过 ${item.max_item_chars} 字`);
    } else if (item.edit_kind === 'time') {
      value = raw;
      if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(value)) errors.push(`${item.label} 必须是 HH:MM 格式`);
    } else {
      value = Number(raw);
      if (!Number.isFinite(value)) errors.push(`${item.label} 必须是数字`);
      if (item.edit_kind === 'int' && !Number.isInteger(value)) errors.push(`${item.label} 必须是整数`);
      if (value < item.min || value > item.max) errors.push(`${item.label} 需 ${item.min}～${item.max}`);
    }
    patch[item.label] = value;
  }
  const minimum = patch['评论字数下限'];
  const maximum = patch['评论字数上限'];
  if (Number.isFinite(minimum) && Number.isFinite(maximum) && minimum > maximum) errors.push('评论字数下限不能大于上限');
  return { patch, errors };
}
async function saveSettings() {
  const { patch, errors } = collectSettingsPatch();
  if (errors.length) { toast(errors[0]); return; }
  const result = await postJson('/api/settings', { patch }, '保存失败');
  if (!result) return;
  state.settingsEditing = false;
  toast('已保存并通过测试；重启 UI 服务后生效');
  const refreshed = await fetch('/api/settings');
  state.settings = await refreshed.json();
  resetSettingsDraft();
  render();
}
const AUTO_SEND_CONFIRM_TEXT = '开启自动发送';
async function setAutoSend(enable) {
  let confirmText = null;
  if (enable) {
    if (!window.confirm('开启后每天将按设定时间自动审稿并自动发送通过全部校验的评论（浏览器自动点击，仍受全局额度与风控约束）。确定继续？')) return;
    confirmText = window.prompt(`此操作开启每日自动发送。请输入「${AUTO_SEND_CONFIRM_TEXT}」以确认`);
    if (confirmText !== AUTO_SEND_CONFIRM_TEXT) { toast('确认文字不匹配，未开启'); return; }
  } else if (!window.confirm('关闭自动发送并恢复人工手动发送？')) return;
  const result = await postJson('/api/automation', { action: enable ? 'enable' : 'disable', confirm: confirmText }, '操作失败');
  if (!result) return;
  toast(result.message || '已更新');
  const [settingsRes, accountsRes] = await Promise.all([fetch('/api/settings'), fetch('/api/accounts')]);
  state.settings = await settingsRes.json();
  state.accounts = await accountsRes.json();
  resetSettingsDraft();
  render();
}
function renderSettings() {
  const data = state.settings || {};
  const sections = data.sections || [];
  const safety = sections.find(section => section.id === 'safety') || { items: [] };
  const findValue = (label) => (safety.items.find(item => item.label === label) || {}).value || '—';
  const metrics = [
    ['全自动总开关', findValue('全自动总开关'), '自动提交 ' + findValue('自动提交'), '设'],
    ['全局外发额度', findValue('全局外发额度'), '真实发送必须人工确认', '收'],
    ['配置分组', sections.length, '来自本机 config/ 目录', '▤'],
    ['真实素材', (sections.find(section => section.id === 'assets') || { items: [] }).items.find(item => item.label === '真实素材数量')?.value || '—', '演示素材不可发布', '图'],
  ];
  const actions = state.settingsEditing
    ? '<button class="button secondary small" data-settings-cancel>取消</button><button class="button small" data-settings-save>保存并校验</button>'
    : `<button class="button small" data-settings-edit>编辑白名单字段</button>`;
  return `<div class="settings-page">${heading('当前生效配置', '设置', data.editable_note || '仅白名单字段可编辑；安全字段保持只读。', actions)}
  ${state.settingsEditing ? `<div class="notice"><strong>受控编辑模式</strong><p>仅 ${data.editable_count} 个白名单字段可修改。保存前自动备份，写回后运行全量测试；测试失败自动回滚。修改需重启 UI 服务后生效。</p></div>` : ''}
  <section class="metric-grid" aria-label="设置概览">${metricGrid(metrics, '设置概览')}</section>
  <div class="settings-grid">${sections.map(section => {
    const autoBtn = section.id === 'automation'
      ? (data.auto_send_enabled
        ? '<button class="button secondary small" data-auto-disable>关闭自动发送</button>'
        : '<button class="button small" data-auto-enable>开启自动发送</button>')
      : '';
    return `<section class="panel settings-panel ${section.tone === 'amber' ? 'settings-alert' : ''}">
    <div class="panel-header"><div><h2>${esc(section.title)}</h2>${section.version ? `<small>${esc(section.version)}</small>` : ''}</div>${autoBtn}<span class="tag ${section.tone === 'amber' ? 'amber' : 'neutral'}">${section.items.length} 项</span></div>
    <div class="settings-list">${section.items.map(item => `<div class="settings-row"><span>${esc(item.label)}</span>${settingsValue(item)}</div>`).join('')}</div>
    ${section.note ? `<div class="notice"><p>${esc(section.note)}</p></div>` : ''}
  </section>`;}).join('')}</div>
  <section class="panel ops-panel">
    <div class="panel-header"><div><h2>配置相关命令</h2><small>复制后在终端执行；UI 不修改任何文件</small></div></div>
    ${commandList(data.commands)}
  </section>
  <p class="prototype-note">设置页不展示 Cookie、作者 ID 或 secrets/ 内容 · 自动发送默认关闭，开启需二次确认并输入确认文字 · 本机调度的安装与卸载仍在终端执行</p></div>`;
}
function render() {
  if (!state.data) return;
  $('#app').innerHTML = state.view === 'dashboard' ? renderDashboard() : state.view === 'posts' ? renderPosts() : state.view === 'review' ? renderReview() : state.view === 'runs' ? renderRuns() : state.view === 'accounts' ? renderAccounts() : state.view === 'report' ? renderReportView() : state.view === 'settings' ? renderSettings() : renderAssets();
  $('#post-nav-count').textContent = allPosts().length;
  $('#review-nav-count').textContent = state.data.drafts.filter(d => (state.draftStatus[d.id] || d.status)==='pending_review').length;
  $('#asset-nav-count').textContent = state.demoAssets?.assets?.length ?? '—';
  $('#runs-nav-count').textContent = state.ops?.runs?.length ?? 0;
  $('#accounts-nav-count').textContent = state.accounts?.summary?.eligible ?? 0;
}
function nextDraft() {
  const index = state.data.drafts.findIndex(item => item.id === state.selectedDraftId);
  state.selectedDraftId = state.data.drafts[(index+1)%state.data.drafts.length].id;
  state.editing = false;
  render();
}
document.addEventListener('error', event => {
  if (event.target.tagName === 'IMG' && event.target.closest('.note-image')) {
    event.target.closest('.note-image').classList.add('failed');
  }
}, true);
document.addEventListener('click', event => {
  const view = event.target.closest('[data-view]');
  if (view) { setView(view.dataset.view); return; }
  const soon = event.target.closest('[data-soon]');
  if (soon) { toast(soon.dataset.soon); return; }
  const settingsEdit = event.target.closest('[data-settings-edit]');
  if (settingsEdit) { resetSettingsDraft(); state.settingsEditing = true; render(); return; }
  const settingsCancel = event.target.closest('[data-settings-cancel]');
  if (settingsCancel) { state.settingsEditing = false; resetSettingsDraft(); render(); return; }
  const settingsSave = event.target.closest('[data-settings-save]');
  if (settingsSave) { saveSettings(); return; }
  const autoEnable = event.target.closest('[data-auto-enable]');
  if (autoEnable) { setAutoSend(true); return; }
  const autoDisable = event.target.closest('[data-auto-disable]');
  if (autoDisable) { setAutoSend(false); return; }
  const reportLink = event.target.closest('[data-report-file]');
  if (reportLink) { event.preventDefault(); openReport(reportLink.dataset.reportFile); return; }
  const variantTab = event.target.closest('[data-report-variant]');
  if (variantTab) {
    const parts = variantTab.dataset.reportVariant.split(':');
    const index = Number(parts.pop());
    const key = parts.join(':');
    state.reportVariant[key] = index;
    render();
    return;
  }
  const filterChip = event.target.closest('[data-report-filter]');
  if (filterChip) { state.reportFilter = filterChip.dataset.reportFilter; render(); return; }
  const copy = event.target.closest('[data-copy]');
  if (copy) {
    const value = copy.dataset.copy;
    const done = () => toast('命令已复制到剪贴板');
    if (navigator.clipboard?.writeText) navigator.clipboard.writeText(value).then(done).catch(() => fallbackCopy(value, done));
    else fallbackCopy(value, done);
    return;
  }
  const openDraft = event.target.closest('[data-open-draft]');
  if (openDraft) { state.selectedDraftId = openDraft.dataset.openDraft; setView('review'); return; }
  const postLink = event.target.closest('[data-original-link]');
  if (postLink) return;
  const postRow = event.target.closest('[data-post-id]');
  if (postRow) {
    state.selectedPostId = postRow.dataset.postId;
    document.querySelectorAll('[data-post-id]').forEach(row => row.classList.toggle('selected',row===postRow));
    $('#post-detail').innerHTML = postDetail(currentPost());
    return;
  }
  const draftButton = event.target.closest('[data-draft-id]');
  if (draftButton) { state.selectedDraftId = draftButton.dataset.draftId; state.editing=false; render(); return; }
  const variant = event.target.closest('[data-variant]');
  if (variant) {
    const index = Number(variant.dataset.variant);
    state.selectedVariants[state.selectedDraftId]=index;
    state.editing=false;
    render();
    if (isRealBatch()) reviewAction('select_variant', { variant: index + 1, silent: true });
    return;
  }
  const action = event.target.closest('[data-action]')?.dataset.action;
  if (!action) return;
  const draft = currentDraft();
  if (action === 'toggle-edit') { state.editing=!state.editing; render(); }
  if (action === 'save-edit') {
    const value = $('#comment-textarea').value.trim();
    if (!value) { toast('评论不能为空'); return; }
    const index = variantIndex(draft);
    if (!isRealBatch()) {
      draft.variants[index].text = value;
      draft.variants[index].conversion_fields_stale = true;
      state.dirtyVariants[`${draft.id}:${index}`] = true;
      state.editing=false; render(); toast('仅在原型中暂存；当前修改尚未复验，不能批准');
      return;
    }
    reviewAction('edit', { text: value, variant: index + 1, evidence: draft.variants[index]?.used_evidence || [] });
    return;
  }
  if (action === 'approve') {
    if (!isRealBatch()) { state.draftStatus[draft.id]='approved'; render(); toast('已在原型中批准，不会写入真实批次'); return; }
    reviewAction('approve', { variant: variantIndex(draft) + 1 });
    return;
  }
  if (action === 'reject') {
    if (!isRealBatch()) { state.draftStatus[draft.id]='rejected_local'; render(); toast('已在原型中拒绝，未写入审核历史'); return; }
    reviewAction('reject');
    return;
  }
  if (action === 'next-draft') nextDraft();
  if (action === 'ui-send') uiSend(draft);
  if (action === 'ui-confirm-visible') uiConfirmVisibility(draft, true);
  if (action === 'ui-confirm-invisible') uiConfirmVisibility(draft, false);
  if (action === 'ui-retry') uiRetry(draft);
  const accountAction = event.target.closest('[data-account-action]');
  if (accountAction) {
    const kind = accountAction.dataset.accountAction;
    const id = accountAction.dataset.id || '';
    if (kind === 'add') {
      const newId = window.prompt('新账号 ID（小写字母开头，2~24 位，例如 secondary）：');
      if (!newId) return;
      const limitInput = window.prompt('该账号每日真实外发额度（1~20 条）：', '5');
      if (limitInput === null) return;
      accountsMutate({ action: 'add', id: newId.trim(), daily_limit: Number(limitInput) });
      return;
    }
    if (kind === 'toggle') {
      const enable = accountAction.dataset.enabled === '1';
      accountsMutate({ action: 'update', id, enabled: enable },
        enable ? `确认启用账号 ${id}？（要求已完成扫码登录并登记作者 ID）` : `确认停用账号 ${id}？`);
      return;
    }
    if (kind === 'limit') {
      const value = window.prompt(`账号 ${id} 的每日真实外发额度（0~20 条）：`, accountAction.dataset.current || '5');
      if (value === null) return;
      accountsMutate({ action: 'update', id, daily_limit: Number(value) });
      return;
    }
    if (kind === 'detect') {
      accountsMutate({ action: 'detect_identity', id });
      return;
    }
    if (kind === 'remove') {
      accountsMutate({ action: 'remove', id }, `确认删除账号 ${id}？（有发送记录的账号不可删除，只能停用）`);
      return;
    }
  }
  if (action === 'send-demo') toast(draft.demo_image_decision ? '演示配图来自 App Store 官方截图，不可直接发送；请替换为手机实拍素材' : isRealBatch() ? `草稿 ${draft.status}；发送请用审稿页「发送这条评论」按钮（真实批次）` : 'UI 原型不会真实外发；当前草稿没有演示配图');
});
async function uiSend(draft) {
  const variant = draft.variants[draft.selected_variant ?? 0] || draft.variants[0];
  const confirmed = window.confirm(
    `确认发送这条评论到小红书？\n\n帖子：${(draft.post_title || '').slice(0, 40)}\n\n评论：${variant.text}\n\n· 点击「确定」后浏览器将自动打开帖子、填入并点击发送\n· 发送仍受每日额度与风控停止规则约束\n· 发出后无法撤回`,
  );
  if (!confirmed) return;
  toast('正在发送（浏览器流程约 30-60 秒，请勿关闭弹出的浏览器）…');
  const result = await postJson('/api/send', { date: state.data.date, draft_id: draft.id }, '发送失败');
  await refreshBatch();
  if (!result) return;
  toast('✓ 已提交发送！' + (result.next_step || '请到原帖确认评论可见'));
}
async function uiConfirmVisibility(draft, visible) {
  if (!visible && !window.confirm('确认评论在原帖中不可见？将记录为发送失败。')) return;
  const result = await postJson('/api/send-confirm', { date: state.data.date, draft_id: draft.id, visible }, '补记失败');
  if (!result) return;
  await refreshBatch();
  toast(visible ? '✓ 已补记为「确认发送并可见」' : '已记录为发送失败；该帖不可换号重发');
}
async function uiRetry(draft) {
  if (!isRealBatch()) { toast('UI 原型不执行状态恢复'); return; }
  const result = await postJson('/api/send-confirm', { date: state.data.date, draft_id: draft.id, visible: null }, '恢复失败');
  if (!result) return;
  await refreshBatch();
  toast('已恢复为可发送；可再次点击「发送这条评论」');
}
async function accountsMutate(payload, confirmText) {
  if (confirmText && !window.confirm(confirmText)) return;
  const result = await postJson('/api/accounts-mutate', payload, '操作失败');
  if (!result) return;
  const accountsResponse = await fetch('/api/accounts');
  if (accountsResponse.ok) state.accounts = await accountsResponse.json();
  render();
  toast(result.message || '已更新');
}
document.addEventListener('input', event => {
  if (event.target.id === 'post-search') {
    state.query=event.target.value;
    $('#post-rows').innerHTML=postRows();
    $('#filter-count').textContent=`${filteredPosts().length} 条结果`;
  }
});
document.addEventListener('change', event => {
  if (event.target.id === 'status-filter') { state.filter=event.target.value; render(); }
});
window.addEventListener('hashchange', () => {
  const hash = location.hash.slice(1);
  if (['dashboard','posts','review','assets','runs','accounts','report','settings'].includes(hash) && hash !== state.view) setView(hash);
});
const isRealBatch = () => state.data?.synthetic === false;
async function refreshBatch() {
  const [runResponse, batchResponse] = await Promise.all([fetch('/api/run'), fetch('/api/batch')]);
  if (runResponse.ok) {
    const run = await runResponse.json();
    if (run.available !== false && Array.isArray(run.drafts) && run.drafts.length) state.data = run;
  }
  if (batchResponse.ok) state.batch = await batchResponse.json();
  resetSettingsDraft();
  render();
}
async function reviewAction(action, extra = {}) {
  const draft = currentDraft();
  const { silent = false, ...payload } = extra;
  const result = await postJson('/api/review', { date: state.data.date, draft_id: draft.id, action, ...payload }, '操作失败');
  if (!result) return;
  state.editing = false;
  delete state.draftStatus[draft.id];
  delete state.dirtyVariants[`${draft.id}:${variantIndex(draft)}`];
  await refreshBatch();
  if (!silent) toast(result.message || '已写入真实批次');
}
function updateDataPill() {
  const pill = document.querySelector('.demo-pill');
  if (!pill) return;
  const real = state.data && state.data.synthetic === false;
  pill.classList.toggle('real', real);
  pill.innerHTML = real
    ? `<span></span>真实采集数据 · ${esc(state.data.date || '')}`
    : '<span></span>合成演示数据';
  const info = document.getElementById('batch-info');
  if (info) {
    info.dataset.soon = real
      ? `当前为${state.data.source === 'collected' ? '真实采集' : '导入'}批次：${state.data.date}`
      : '当前为合成演示批次：2026-12-04';
  }
}
async function init() {
  try {
    let payload = null;
    try {
      const runResponse = await fetch('/api/run');
      if (runResponse.ok) {
        const run = await runResponse.json();
        if (run.available !== false && Array.isArray(run.drafts) && run.drafts.length) payload = run;
      }
    } catch (_) { /* 无真实批次时回退演示数据 */ }
    if (!payload) {
      const response = await fetch('/api/demo');
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      payload = await response.json();
    }
    const [assetResponse, opsResponse, accountsResponse, settingsResponse, batchResponse] = await Promise.all([
      fetch('/api/demo-assets'), fetch('/api/ops'), fetch('/api/accounts'), fetch('/api/settings'), fetch('/api/batch'),
    ]);
    if (!assetResponse.ok || !opsResponse.ok || !accountsResponse.ok || !settingsResponse.ok || !batchResponse.ok) {
      throw new Error(`HTTP ${assetResponse.status}/${opsResponse.status}/${accountsResponse.status}/${settingsResponse.status}`);
    }
    state.data=payload;
    state.demoAssets=await assetResponse.json();
    state.ops=await opsResponse.json();
    state.accounts=await accountsResponse.json();
    state.settings=await settingsResponse.json();
    state.batch=await batchResponse.json();
    resetSettingsDraft();
    updateDataPill();
    const hash=location.hash.slice(1);
    if (['dashboard','posts','review','assets','runs','accounts','report','settings'].includes(hash)) state.view=hash;
    setView(state.view);
  } catch (error) {
    $('#app').innerHTML=`<div class="error-box"><strong>无法读取批次数据</strong><p>请确认通过 python3 ui/serve.py 打开页面，而不是直接打开 HTML 文件。</p><small>${esc(error.message)}</small></div>`;
  }
}
init();
