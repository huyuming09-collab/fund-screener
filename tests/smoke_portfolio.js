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
  + '  globalThis.__pf = { S: S, UI: UI, render: render, renderRecs: renderRecs, renderHoldings: renderHoldings, quickEditPatch: quickEditPatch };\n})();\n';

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
chk('经典夹具设置仍默认 classic 且保留原 U 输入', mainSettings.includes('id="setDcaMode"') && mainSettings.includes('value="classic" selected') && mainSettings.includes('id="setU"'));
const overview = htmlOf('secOverview');
chk('总览显示「权益类（按桶）」', overview.includes('权益类（按桶）'));
chk('总览注明按桶口径与模拟记账', overview.includes('按桶归类，未穿透基金持仓') && overview.includes('不会向基金公司下单'));
chk('季度再平衡改为紧凑卡片', overview.includes('rb-card') && overview.includes('本季不再提醒'));
chk('再平衡摘要说明缺口与可用资金', overview.includes('需补') && overview.includes('可用弹药'));

const weekHoldings = htmlOf('secWeekHoldings');
chk('本周显示仓位一览', weekHoldings.includes('仓位一览') && weekHoldings.includes('bgrid'));
chk('仓位一览空桶也显示', weekHoldings.includes('国证价值100') && weekHoldings.includes('自由现金流'));

const holdings = htmlOf('secHoldings');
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
chk('本周动作有买入合计与说明折叠', signals.includes('act-total') && signals.includes('本周参考买入') && signals.includes('只列需要动作的指数'));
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

// 3) SQ40（按参与只数 N 定每只基数）：规则行、设置卡片与预览可见；默认 classic 不受影响
renderFixture('sq40');
const sqPlans = htmlOf('secPlans');
const sqSettings = htmlOf('secSettings');
chk('SQ40 计划规则行显示 N/每只基数与十元取整口径',
  sqPlans.includes('SQ40 · 每只每份 U') && sqPlans.includes('参与 5 只（N=5，每月首周锁定）')
  && sqPlans.includes('每只每月 1 份基数') && sqPlans.includes('0.4%×A0÷√N'));
chk('SQ40 设置卡片暴露规则选择与固定基准 A0 输入',
  sqSettings.includes('id="setDcaMode"') && sqSettings.includes('value="sq40" selected')
  && sqSettings.includes('id="setSq40A0"') && sqSettings.includes('value="56993"')
  && sqSettings.includes('id="setPreviewSq40"'));
chk('SQ40 预览按 N=5 与固定 A0 计算基数、周每份 U 与档位',
  sqSettings.includes('N=5（参与 5 只') && sqSettings.includes('每只每月 1 份基数 ¥101.95')
  && sqSettings.includes('周每份 U ¥23.53') && sqSettings.includes('5 份 ¥120') && sqSettings.includes('1 份 ¥20'));
chk('SQ40 计划本周金额来自 10 元取整档位而不是 0 元',
  sqPlans.includes('¥70') || sqPlans.includes('¥30') || sqPlans.includes('¥50') || sqPlans.includes('¥120'));

// 4) SQ40 未设固定 A0：必须等待而非显示 0 元可买
renderFixture('sq40wait');
const sqWaitOverview = htmlOf('secOverview');
const sqWaitSignals = htmlOf('secSignals');
const sqWaitPlans = htmlOf('secPlans');
chk('SQ40 未设 A0 总览给出去填固定 A0 的入口',
  sqWaitOverview.includes('SQ40 已开启，还没设置固定基准 A0') && sqWaitOverview.includes('去填固定 A0'));
chk('SQ40 未设 A0 信号显示待设固定基准 A0 而非可买金额',
  sqWaitSignals.includes('待设固定基准 A0') && !sqWaitSignals.includes('本周参考买 0 份'));
chk('SQ40 未设 A0 计划显示待设固定基准 A0 且不出现 0 元金额',
  sqWaitPlans.includes('待设固定基准 A0') && !sqWaitPlans.includes('¥0.00'));

console.log('SMOKE PASS: ' + checks + ' checks');
