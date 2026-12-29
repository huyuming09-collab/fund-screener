// 持仓/定投参考页前端 smoke：不依赖浏览器或第三方包。
// 用最小假 DOM 渲染真实 build_view 夹具，检查关键区块可渲染且新口径文案存在。
// 用法：node tests/smoke_portfolio.js <fixture.json>（夹具由 tests/test_portfolio_web.py 生成）
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const root = path.resolve(__dirname, '..');
const html = fs.readFileSync(path.join(root, 'web', 'portfolio.html'), 'utf8');
const source = fs.readFileSync(path.join(root, 'web', 'portfolio.js'), 'utf8');
const fixture = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));

// 最小元素：只记录被写入的 innerHTML/textContent，不解析 DOM。
const elements = {};
function makeEl(id) {
  return {
    id: id,
    innerHTML: '',
    textContent: '',
    className: '',
    value: '',
    dataset: {},
    style: {},
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    addEventListener() {},
    setAttribute() {},
    removeAttribute() {},
    focus() {},
  };
}
for (const m of html.matchAll(/\bid="([^"]+)"/g)) elements[m[1]] = makeEl(m[1]);

global.document = {
  readyState: 'loading',
  title: '',
  getElementById: id => elements[id] || null,
  querySelector: sel => sel && sel[0] === '#' ? (elements[sel.slice(1).split(/[ .>]/)[0]] || null) : null,
  querySelectorAll: () => [],
  addEventListener() {},
  createElement: () => makeEl('created'),
  body: { appendChild() {} },
};
global.window = { scrollTo() {}, confirm: () => true };
global.location = { hash: '' };
global.history = { replaceState() {} };

// 去掉页面自启动（boot 会请求本地服务），只暴露渲染函数和状态供夹具驱动。
const marker = "  if (document.readyState === 'loading')";
const at = source.lastIndexOf(marker);
assert.ok(at > 0, '找不到前端启动标记');
const instrumented = source.slice(0, at)
  + '  globalThis.__pf = { S: S, UI: UI, render: render, renderRecs: renderRecs, renderHoldings: renderHoldings, quickEditPatch: quickEditPatch, openBatchPlanSetup: openBatchPlanSetup, saveBatchPlanFromModal: saveBatchPlanFromModal, scheduleFieldsHtml: scheduleFieldsHtml, recommendedPlanCandidates: recommendedPlanCandidates, openRecommendedPlanSetup: openRecommendedPlanSetup };\n})();\n';

const ctx = vm.createContext(global);
vm.runInContext(instrumented, ctx, { filename: 'portfolio.js' });
const pf = global.__pf;
assert.ok(pf && pf.render && pf.renderRecs, '前端未暴露渲染函数');

function renderFixture(which) {
  const f = fixture[which];
  pf.S.state = f.state;
  pf.S.view = f.view;
  pf.S.loading = false;
  pf.UI.valFilter = 'all';
  pf.UI.valQuery = '';
  pf.UI.valType = 'all';
  pf.UI.valShowAll = false;
  pf.UI.quickEditId = null;
  pf.render();
}
function htmlOf(id) { return elements[id].innerHTML; }
function rowCount(recsHtml) { return (recsHtml.match(/<div class="cell-main">/g) || []).length; }

let checks = 0;
function chk(name, ok) { assert.ok(ok, name); checks++; console.log('PASS ' + name); }

// 1) 主夹具（A0 已设）：总览、持仓、信号、计划、估值的可读性优化与无异常渲染
renderFixture('main');
const tabs = html.match(/<nav class="tabs"[\s\S]*?<\/nav>/);
chk('顶部只保留 3 个页签', tabs && (tabs[0].match(/class="tab(?: active)?"/g) || []).length === 3);
chk('主区只有 3 个顶层 pane', (html.match(/<section class="pane/g) || []).length === 3);
const mainSettings = htmlOf('secSettings');
chk('旧版 classic 夹具显示兼容提示并保留原 U 输入',
  mainSettings.includes('旧版 classic 口径') && mainSettings.includes('id="setU"')
  && !mainSettings.includes('id="setDcaMode"') && !mainSettings.includes('id="setSq40A0"'));
const overview = htmlOf('secOverview');
chk('总览 hero 用三顶桶卡片并带组锚点',
  overview.includes('href="#group-dividend"') && overview.includes('href="#group-bond"')
  && overview.includes('href="#group-index"') && overview.includes('目标 30%')
  && overview.includes('底仓 + 灵活仓 · 不设目标') && overview.includes('主动 + 被动 · 不设目标'));
chk('总览只有红利桶带目标与偏离，债券/指数桶不显示超配低配',
  overview.includes('低配 ¥1,413') && !overview.includes('较参考')
  && !overview.includes('距底线还差') && overview.includes('弹药合计参考 60%、不参与再平衡'));
chk('总览注明按桶口径与模拟记账', overview.includes('按桶归类，未穿透基金持仓') && overview.includes('不会向基金公司下单'));
chk('季度再平衡改为紧凑卡片', overview.includes('rb-card') && overview.includes('本季不再提醒'));
chk('再平衡摘要说明缺口与可用资金', overview.includes('需补') && overview.includes('可用弹药'));

const weekHoldings = htmlOf('secWeekHoldings');
chk('本周显示仓位一览', weekHoldings.includes('仓位一览') && weekHoldings.includes('alloc-grid'));
chk('仓位一览按三顶桶分组并带组锚点',
  weekHoldings.includes('id="group-dividend"') && weekHoldings.includes('id="group-bond"')
  && weekHoldings.includes('id="group-index"') && weekHoldings.includes('红利低波100')
  && weekHoldings.includes('自由现金流') && weekHoldings.includes('国证价值100'));
chk('债券分底仓与灵活仓、指数分主动与被动，底层细分不设目标',
  weekHoldings.includes('底仓 + 灵活仓 · 不设目标') && weekHoldings.includes('主动 + 被动 · 不设目标')
  && weekHoldings.includes('债券中的灵活仓 · 不设目标') && weekHoldings.includes('指数中的主动仓位 · 不设目标')
  && weekHoldings.includes('指数中的被动仓位 · 不设目标') && weekHoldings.includes('底线 10% · 只补不卖')
  && weekHoldings.includes('目标 20%') && weekHoldings.includes('目标 5%'));
chk('仓位一览空桶也显示', weekHoldings.includes('国证价值100') && weekHoldings.includes('自由现金流'));

const holdings = htmlOf('secHoldings');
chk('持仓页按三顶桶分组（3 个组头 + 组目标说明）',
  (holdings.match(/hold-group-head/g) || []).length === 3 && holdings.includes('hold-group-goal')
  && holdings.includes('底仓 + 灵活仓 · 不设目标') && holdings.includes('主动 + 被动 · 不设目标'));
chk('持仓卡片标签用新版子仓短名，不再显示旧桶名',
  holdings.includes('<span class="tag">底仓</span>') && holdings.includes('<span class="tag">灵活仓</span>')
  && holdings.includes('<span class="tag">被动</span>') && holdings.includes('<span class="tag">红利低波100</span>')
  && !holdings.includes('弹药·已投指数') && !holdings.includes('弹药·债券基金')
  && !holdings.includes('债券底仓') && !holdings.includes('弹药·主动权益'));
chk('持仓显示净值日期', holdings.includes('净值 1.0000（2026-12-25）') || holdings.includes('净值 1.0000（2020-01-01）'));
chk('陈旧净值有提醒', holdings.includes('净值较旧'));
chk('持仓改为卡片式并提供快速修改', holdings.includes('hold-list') && holdings.includes('改份额') && holdings.includes('holding-quick-edit'));

pf.UI.quickEditId = 'h1';
pf.render();
const quickHoldings = htmlOf('secHoldings');
chk('点改份额展开输入框', quickHoldings.includes('quickHoldingInput') && quickHoldings.includes('保存') && quickHoldings.includes('取消'));
const fundPatched = pf.quickEditPatch(pf.S.state.holdings.find(function (h) { return h.id === 'h1'; }), '150.5');
chk('快速改份额只替换份额并保留其他字段', fundPatched.shares === 150.5 && fundPatched.name === '红利测试基金' && fundPatched.bucket === 'dividend');
const cashPatched = pf.quickEditPatch(pf.S.state.holdings.find(function (h) { return h.kind === 'cash'; }), '5123.456');
chk('快速改现金四舍五入到分', cashPatched.amount === 5123.46);
let badRejected = false;
try { pf.quickEditPatch(pf.S.state.holdings.find(function (h) { return h.id === 'h1'; }), '-1'); } catch (e) { badRejected = true; }
chk('快速修改拒绝负数', badRejected);
pf.UI.quickEditId = null;
pf.render();

const signals = htmlOf('secSignals');
chk('本周动作只列动作项并折叠其余', signals.includes('week-actions') && signals.includes('do-item') && signals.includes('查看其余'));
chk('本周动作有买入合计与说明折叠', signals.includes('act-total') && signals.includes('本周推荐买入') && signals.includes('只列需要动作的指数'));
chk('本周动作提示自动记账只写模拟持仓', signals.includes('自动记账只写本页模拟持仓'));

const plans = htmlOf('secPlans');
chk('新计划显示下周生效', plans.includes('下周生效'));
chk('定投提示不追溯创建当周', plans.includes('不追溯创建当周'));

let recs = htmlOf('secRecs');
chk('估值表头改为「综合分位」', recs.includes('综合分位') && !recs.includes('10 年分位'));
chk('估值有搜索与类型筛选', recs.includes('id="valSearch"') && recs.includes('id="valType"'));
chk('估值按可用历史标注窗口', recs.includes('近 5 年') || recs.includes('近5年'));
chk('估值陈旧有警示', recs.includes('估值陈旧'));
chk('估值默认只展示前 30 条', rowCount(recs) === 30 && recs.includes('默认前 30 条'));
chk('估值默认提供展开全部', recs.includes('展开全部 40 只'));

pf.UI.valShowAll = true;
pf.renderRecs();
recs = htmlOf('secRecs');
chk('展开后展示全部 40 条', rowCount(recs) === 40 && recs.includes('收起，只看前 30 条'));

pf.UI.valShowAll = false;
pf.UI.valQuery = '测试指数03';
pf.renderRecs();
recs = htmlOf('secRecs');
chk('估值搜索按名称/代码过滤', rowCount(recs) === 1 && recs.includes('匹配 1 只'));

pf.UI.valQuery = '';
pf.UI.valType = '行业';
pf.renderRecs();
recs = htmlOf('secRecs');
chk('估值类型过滤', rowCount(recs) === 20 && recs.includes('匹配 20 只'));
pf.UI.valType = 'all';

// 2) 未设 A0：不得出现可以买 0 元的操作；显示去设置入口
renderFixture('wait');
const waitOverview = htmlOf('secOverview');
chk('未设 A0 总览给出设置入口', waitOverview.includes('去设置 A0') && waitOverview.includes('notice-inline'));
const waitSignals = htmlOf('secSignals');
chk('未设 A0 信号显示待设基数而非买入', waitSignals.includes('待设每份基数') && !waitSignals.includes('本周参考买 0 份') && !/<div class="do-amt"><b>¥0<\/b>/.test(waitSignals));
const waitPlans = htmlOf('secPlans');
chk('未设 A0 计划显示金额未算', waitPlans.includes('待设每份基数') && waitPlans.includes('金额未算') && !waitPlans.includes('¥0.00'));

// 3) SQ40（默认；A0=当前总资产）：规则行、只读设置卡片、预览与三顶桶渲染
renderFixture('sq40');
const sqPlans = htmlOf('secPlans');
const sqSettings = htmlOf('secSettings');
const sqOverview = htmlOf('secOverview');
const sqWeek = htmlOf('secWeekHoldings');
const sqHoldings = htmlOf('secHoldings');
chk('SQ40 计划规则行显示 N/每只基数与十元取整口径',
  sqPlans.includes('SQ40 · 每只每份 U ¥2.25') && sqPlans.includes('参与 5 只（N=5，每月首周锁定）')
  && sqPlans.includes('每只每月 1 份基数 ¥9.75') && sqPlans.includes('0.4%×A0÷√N')
  && sqPlans.includes('A0 每季首个处理周按当时总资产锁定') && sqPlans.includes('当前为预览'));
chk('SQ40 设置卡片只读展示新规则，不再有模式切换与固定 A0 输入',
  !sqSettings.includes('id="setDcaMode"') && !sqSettings.includes('id="setSq40A0"')
  && sqSettings.includes('按参与只数 N 定每只基数') && sqSettings.includes('id="setPreviewSq40"')
  && sqSettings.includes('当季首个处理周锁定') && !sqSettings.includes('每次同步开始时的总资产')
  && sqSettings.includes('<details class="help"><summary>SQ40 口径与计算（只决定参考金额）</summary>'));
chk('SQ40 未锁定时按当前总资产预览 A0=5450、N=5 计算月基数/周 U/十元档位',
  sqSettings.includes('A0 = ¥5,450（2026Q4 未锁定，按当前总资产预览，首个处理周锁定）') && sqSettings.includes('N=5（参与 5 只')
  && sqSettings.includes('每只每月 1 份基数 ¥9.75') && sqSettings.includes('周每份 U ¥2.25')
  && sqSettings.includes('5 份 ¥10') && sqSettings.includes('1 份 ¥0'));
chk('SQ40 计划本周金额来自 10 元取整档位而不是 0 元',
  sqPlans.includes('5 份 · ¥10') && sqPlans.includes('3 份 · ¥10'));
chk('SQ40 总览/仓位/持仓沿用三顶桶结构与偏离展示',
  sqOverview.includes('低配 ¥1,425') && !sqOverview.includes('较参考') && !sqOverview.includes('距底线还差')
  && sqWeek.includes('债券中的灵活仓 · 不设目标') && sqWeek.includes('id="group-index"')
  && (sqHoldings.match(/hold-group-head/g) || []).length === 3);
chk('SQ40 信号卡明确为只作估值参考，不再叫本周动作',
  htmlOf('secSignals').includes('SQ40 参考信号') && !htmlOf('secSignals').includes('本周动作'));

// 4) SQ40 当前总资产为 0：必须等待而非显示 0 元可买
renderFixture('sq40wait');
const sqWaitOverview = htmlOf('secOverview');
const sqWaitSignals = htmlOf('secSignals');
const sqWaitPlans = htmlOf('secPlans');
chk('SQ40 总资产为 0 时总览提示 A0 自动取当前总资产并给出检查持仓入口',
  sqWaitOverview.includes('SQ40 的 A0 每季度按当时总资产锁定一次') && sqWaitOverview.includes('请检查持仓')
  && sqWaitOverview.includes('检查持仓'));
chk('SQ40 待算基数信号显示待算每份基数而非可买金额',
  sqWaitSignals.includes('待算每份基数') && !sqWaitSignals.includes('本周参考买 0 份'));
chk('SQ40 待算基数计划显示待算每份基数且不出现 0 元金额',
  sqWaitPlans.includes('待算每份基数') && sqWaitPlans.includes('金额未算') && !sqWaitPlans.includes('¥0.00'));

// 5) SQ40 当季已锁定：显示锁定态，季内不再提示“预览”
renderFixture('sq40locked');
const sqLockedSettings = htmlOf('secSettings');
const sqLockedPlans = htmlOf('secPlans');
chk('SQ40 已锁定显示季度锁定 A0，季内不再提示预览',
  sqLockedSettings.includes('A0 = ¥5,450（2026Q4 已季度锁定，季内不变）')
  && !sqLockedSettings.includes('A0 = ¥5,450（2026Q4 未锁定')
  && sqLockedPlans.includes('季内用该锁定值') && !sqLockedPlans.includes('当前为预览'));

// 6) 自定义定投：实际周期/固定金额 + 参考档位/金额只展示
renderFixture('custom');
const cuPlans = htmlOf('secPlans');
chk('自定义计划显示实际金额、周期、待净值状态和参考金额',
  cuPlans.includes('¥500.00') && cuPlans.includes('每月') && cuPlans.includes('待净值')
  && cuPlans.includes('参考：1 份 · ¥120')
  && cuPlans.includes('实际买入按每只计划自己设置的周期和每期金额自动记账'));
chk('定投计划提供修改入口', cuPlans.includes('data-action="plan-edit"') && cuPlans.includes('>修改</button>'));
chk('计划弹窗包含每日/每周几/每月几号周期与金额字段',
  source.includes('function scheduleFieldsHtml') && source.includes("['daily', '每日']")
  && source.includes('每周几定投') && source.includes('每月几号定投')
  && source.includes('每期定投金额（元）') && source.includes("exec_mode: 'custom'"));
const dailyFields = pf.scheduleFieldsHtml('pl', 'daily', 5, 1);
const weeklyFields = pf.scheduleFieldsHtml('pl', 'weekly', 4, 15);
const monthlyFields = pf.scheduleFieldsHtml('pl', 'monthly', 4, 15);
chk('周期控件含每日/每周选周几/每月选几号',
  dailyFields.includes('value="daily" selected') && dailyFields.includes('每日')
  && weeklyFields.includes('value="weekly" selected') && weeklyFields.includes('value="4" selected') && weeklyFields.includes('周四')
  && monthlyFields.includes('value="monthly" selected') && monthlyFields.includes('value="15"'));
renderFixture('main');
const recCands = pf.recommendedPlanCandidates();
chk('按推荐一键设置只列可投的指数基金并带推荐金额',
  recCands.length === 1 && recCands[0].code === 'IDX10' && recCands[0].holding_id === 'h4'
  && recCands[0].amount === 350 && recCands[0].plan_id === 'p2');
pf.openRecommendedPlanSetup();
const recModal = htmlOf('modalBody');
chk('按推荐一键设置弹窗有勾选、逐只可改金额和统一周期字段',
  recModal.includes('按推荐一键设定投') && recModal.includes('id="recPlanList"')
  && recModal.includes('class="rec-pick"') && recModal.includes('class="rec-amount"')
  && recModal.includes('id="rec_freq"') && recModal.includes('id="rec_weekday"'));
pf.UI.modal = null;

// 7) 未设置自定义定投：本周页先提示，计划表可直接统一设置或逐只设置
renderFixture('unsetup');
const unWeek = htmlOf('secWeekPlans');
const unPlans = htmlOf('secPlans');
chk('本周页先列实际定投并给出待设置入口',
  unWeek.includes('1 只计划还没设置周期和金额') && unWeek.includes('待设置')
  && unWeek.includes('data-action="open-batch-plan-setup"') && unWeek.includes('去设置'));
chk('计划表把未配置计划标为待设置并提供统一设置按钮',
  unPlans.includes('统一设置（1 只）') && unPlans.includes('>待设置</span>')
  && unPlans.includes('>设置</button>') && unPlans.includes('>修改</button>'));
chk('长规则折叠到规则与档位说明，不占首屏',
  unPlans.includes('<details class="help"><summary>规则与参考档位</summary>')
  && unPlans.includes('实际扣款只看每只计划的周期与金额'));
chk('本周页把 SQ40 参考信号放在实际定投之后',
  html.indexOf('id="secWeekPlans"') > 0 && html.indexOf('id="secWeekPlans"') < html.indexOf('id="secSignals"')
  && htmlOf('secSignals').includes('不决定实际定投')
  && source.includes('function openBatchPlanSetup') && source.includes('function saveBatchPlanFromModal'));

(async function () {
  pf.openBatchPlanSetup();
  const modalHtml = htmlOf('modalBody');
  chk('统一设置弹窗列出待设置计划、周期和金额输入',
    modalHtml.includes('025506') && modalHtml.includes('id="bpl_freq"') && modalHtml.includes('id="bpl_amount"')
    && pf.UI.modal && pf.UI.modal.type === 'batch-plan');
  elements.bpl_freq = makeEl('bpl_freq');
  elements.bpl_amount = makeEl('bpl_amount');
  elements.bpl_freq.value = 'monthly';
  elements.bpl_amount.value = '300';
  const oldAll = global.document.querySelectorAll;
  let saved = null;
  global.document.querySelectorAll = sel => (sel && sel.indexOf('batch-pick') >= 0 ? [{ value: 'p12' }] : []);
  global.fetch = async function (url, init) {
    saved = JSON.parse(init.body);
    return { ok: true, status: 200, json: async () => ({ ok: true, state: pf.S.state, view: pf.S.view }) };
  };
  await pf.saveBatchPlanFromModal();
  global.document.querySelectorAll = oldAll;
  const patched = saved && saved.plans.find(function (p) { return p.id === 'p12'; });
  const startDate = (pf.S.view.data && pf.S.view.data.today) || pf.S.view.data.asof;
  chk('统一设置只改未配置计划，周期金额与新起始日正确',
    !!patched && patched.exec_mode === 'custom' && patched.custom_freq === 'monthly'
    && patched.custom_monthday === 1 && patched.custom_amount === 300 && patched.start_asof === startDate
    && !!saved.plans.find(function (p) { return p.id === 'p11' && p.custom_amount === 500; })
    && !saved.plans.find(function (p) { return p.id === 'p1' && p.exec_mode === 'custom'; }));
  chk('统一设置保存成功后关闭弹窗', pf.UI.modal === null && !htmlOf('modalBody'));
  console.log('SMOKE PASS: ' + checks + ' checks');
})().catch(function (err) { console.error(err); process.exit(1); });
