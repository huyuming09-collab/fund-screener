(function () {
  'use strict';

  var S = { state: null, view: null, loading: true, lastSync: null };
  var UI = { recAll: false, settingsDirty: false };
  var REC_LIMIT = 15;

  var SIGNAL_CLASS = {
    buy: 'green', sell_pending: 'red', sell_paused: 'amber', sell_start: 'amber',
    sell_done: 'gray', hold: 'gray', stale: 'amber', no_data: 'gray'
  };
  var PLAN_CLASS = {
    paused: 'gray', no_data: 'gray', none: 'gray', no_ammo: 'red', rounded_zero: 'gray',
    pending_nav: 'blue', pending: 'blue', bought: 'green', undone: 'gray', other: 'gray'
  };
  var BUCKET_ADVICE = {
    ammo_index: '低估按周信号加仓 · 高估卖出',
    ammo_active: '不自动交易 · 涨跌都算已用权益',
    ammo_cash: '定投 / 补仓 / 再平衡补足的资金来源'
  };

  var $ = function (sel, root) { return (root || document).querySelector(sel); };

  function esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function fmtMoney(v, digits) {
    if (v == null || !isFinite(Number(v))) return '—';
    var d = digits == null ? 2 : digits;
    return Number(v).toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  function fmtPct(v, digits) {
    if (v == null || !isFinite(Number(v))) return '—';
    var d = digits == null ? 1 : digits;
    return (Number(v) * 100).toFixed(d) + '%';
  }
  function fmtSignedPp(v, digits) {
    if (v == null || !isFinite(Number(v))) return '—';
    var d = digits == null ? 2 : digits;
    var n = Number(v);
    return (n >= 0 ? '+' : '−') + Math.abs(n).toFixed(d) + 'pp';
  }
  function fmtNav(v) {
    if (v == null || !isFinite(Number(v))) return '—';
    return Number(v).toFixed(4);
  }
  function fmtShares(v) {
    if (v == null || !isFinite(Number(v))) return '—';
    return Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 4 });
  }
  function fmtTime(v) {
    if (!v) return '—';
    var t = v instanceof Date ? v : new Date(v);
    if (isNaN(t.getTime())) return String(v);
    return t.toLocaleString('zh-CN', { hour12: false, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
  }
  function parseNum(v) {
    var s = String(v == null ? '' : v).replace(/[,，\s]/g, '');
    if (s === '') return null;
    var n = Number(s);
    return isFinite(n) ? n : null;
  }
  function newId(prefix) {
    return prefix + '_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
  }
  function sectionHead(title, sub, right) {
    return '<div class="sec-head"><div><h2>' + title + '</h2>' + (sub ? '<p class="sub">' + sub + '</p>' : '') + '</div>'
      + (right ? '<div>' + right + '</div>' : '') + '</div>';
  }
  function statCard(label, value, small) {
    return '<div class="stat"><label>' + label + '</label><b>' + value + '</b><small>' + small + '</small></div>';
  }
  function weightBar(w, cls) {
    var x = Math.max(0, Math.min(100, (Number(w) || 0) * 100));
    return '<div class="minibar ' + (cls || '') + '"><i style="width:' + x.toFixed(1) + '%"></i></div>';
  }

  // ------------------------------------------------------------------ API
  async function api(url, opts) {
    var init = Object.assign({ headers: { 'Content-Type': 'application/json' } }, opts || {});
    if (init.body && typeof init.body !== 'string') init.body = JSON.stringify(init.body);
    var res;
    try {
      res = await fetch(url, init);
    } catch (e) {
      throw new Error('无法连接本地模块（请确认已启动 scripts/portfolio_module.py）');
    }
    var j;
    try { j = await res.json(); } catch (e) { j = { ok: false, error: '响应不是 JSON（HTTP ' + res.status + '）' }; }
    if (!res.ok || j.ok === false) throw new Error(j.error || ('请求失败 HTTP ' + res.status));
    return j;
  }

  var toastTimer = null;
  function toast(msg, kind) {
    var el = $('#toast');
    if (!el) return;
    el.textContent = msg;
    el.className = 'toast ' + (kind === 'err' ? 'err' : (kind === 'ok' ? 'ok' : ''));
    el.classList.remove('hidden');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.classList.add('hidden'); }, 4600);
  }

  function applyResp(j) {
    if (j && j.state) S.state = j.state;
    if (j && j.view) S.view = j.view;
    S.loading = false;
    S.lastSync = new Date();
  }

  async function withBusy(btn, fn) {
    if (btn && btn.dataset.busy === '1') return;
    var old = null;
    if (btn) { btn.dataset.busy = '1'; old = btn.textContent; btn.disabled = true; btn.textContent = '处理中…'; }
    try {
      return await fn();
    } catch (err) {
      toast('操作失败：' + (err && err.message ? err.message : err), 'err');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = old; delete btn.dataset.busy; }
    }
  }

  async function sync(force, opts) {
    opts = opts || {};
    try {
      var j = await api('/api/sync' + (force ? '?force=1' : ''), { method: 'POST', body: { force: !!force } });
      applyResp(j);
      render();
      if (!opts.silent) {
        var ev = j.events || [];
        if (ev.length) toast(ev[ev.length - 1], 'ok');
        else toast(force ? '同步完成（已强制刷新净值）' : '同步完成', 'ok');
      }
      return true;
    } catch (err) {
      if (!opts.silent) toast('同步失败：' + (err && err.message ? err.message : err), 'err');
      if (!S.view) renderFatal(err && err.message ? err.message : String(err));
      return false;
    }
  }

  // 列表类保存：holdings / plans / settings，返回服务端响应或 null
  async function persist(payload) {
    try {
      var j = await api('/api/save', { method: 'POST', body: payload });
      applyResp(j);
      render();
      if (j.events && j.events.length) toast(j.events[j.events.length - 1], 'ok');
      else toast('已保存', 'ok');
      return j;
    } catch (err) {
      toast(err && err.message ? err.message : String(err), 'err');
      return null;
    }
  }

  // ------------------------------------------------------------------ Header / Banner / Footer
  function renderHeader() {
    var v = S.view;
    if (!v) { $('#hdrSub').textContent = '尚未连接'; return; }
    var d = v.data || {};
    $('#hdrSub').textContent = '数据基准 ' + (d.asof || '—') + ' · data.js 更新 ' + (d.mtime ? fmtTime(d.mtime) : '—') + ' · 估值库 ' + (d.n_indices || 0) + ' 只指数';
  }

  function renderBanner() {
    var v = S.view, el = $('#banner');
    if (!v) { el.innerHTML = ''; return; }
    var parts = [];
    if (v.warnings && v.warnings.length) {
      parts.push('<div class="alert warn"><b>提示</b><ul>' + v.warnings.map(function (w) { return '<li>' + esc(w) + '</li>'; }).join('') + '</ul></div>');
    }
    var le = v.last_events;
    if (le && le.items && le.items.length) {
      parts.push('<div class="alert info"><b>最近同步（' + esc(le.asof || '—') + '）</b>：' + le.items.map(function (i) { return esc(i); }).join('；') + '</div>');
    }
    el.innerHTML = parts.join('');
  }

  function renderFooter() {
    var fd = (S.view && S.view.data) || {};
    $('#footer').textContent = '本地模块 · 数据基准 ' + (fd.asof || '—') + ' · 页面最近同步 ' + (S.lastSync ? fmtTime(S.lastSync) : '—')
      + ' · ' + ((S.view && S.view.disclaimer) || '历史业绩不代表未来，不构成投资建议。')
      + ' · 独立本地页面，不改变生产评分、榜单与导出。';
  }

  // ------------------------------------------------------------------ 一、总览
  function renderOverview() {
    var v = S.view, a = v.allocation, u = v.unit, q = v.quarter, rb = v.rebalance, st = S.state;
    var rowBy = {};
    (a.rows || []).forEach(function (r) { rowBy[r.bucket] = r; });
    var ammo = a.ammo;
    var total = a.total || 0;
    var missingN = (a.missing || []).length;
    var html = sectionHead('一、总览', '固定仓（债券底仓 + 红利/现金流/价值100）按季度再平衡参考；弹药（指数/主动/现金）按周信号驱动；所有金额单位：元。');

    html += '<div class="stats">';
    html += statCard('总资产', '¥' + fmtMoney(total), (st.holdings || []).length + ' 条持仓' + (missingN ? ' · 缺净值 ' + missingN + ' 条未计入' : ''));
    html += statCard('股票权益', fmtPct(a.equity_weight, 1), '约 ¥' + fmtMoney(a.equity_amount) + ' · 固定权益 30% + 弹药·已投指数 + 弹药·主动');
    html += statCard('弹药现金（可投）', '¥' + fmtMoney(rowBy.ammo_cash ? rowBy.ammo_cash.amount : 0), '弹药合计 ' + fmtPct(ammo.weight, 1) + '（指数 ¥' + fmtMoney(ammo.components.index) + ' / 主动 ¥' + fmtMoney(ammo.components.active) + ' / 现金 ¥' + fmtMoney(ammo.components.cash) + '）');
    html += statCard('每份基准 U', u.unit > 0 ? '¥' + fmtMoney(u.unit_display) : '—', u.source === 'override' ? '自定义覆盖 U' : (u.a0 > 0 ? 'A0 ¥' + fmtMoney(u.a0) + ' × 0.5% × 12/52' : '尚未设置 A0（到下方「设置与数据」填写）'));
    html += '</div>';

    // 配置表
    html += '<div class="table-wrap"><table><thead><tr><th>仓位</th><th>规则 / 目标</th><th class="num">当前金额</th><th>当前占比</th><th>偏离 / 说明</th></tr></thead><tbody>';
    var order = ['bond', 'dividend', 'fcf', 'value100'];
    order.forEach(function (b) {
      var r = rowBy[b];
      if (!r) return;
      var rule, devHtml;
      if (b === 'bond') {
        rule = '下限 10% · 季度只补不卖';
        if (!(total > 0)) devHtml = '<span class="muted">—</span>';
        else if (a.bond.deficit > 0.005) {
          devHtml = '<span class="badge amber">低于下限 ¥' + fmtMoney(a.bond.deficit) + '</span><div class="cell-sub">季度窗口用弹药现金补足（较 10% 下限 ' + fmtSignedPp(r.deviation_pp, 2) + '）</div>';
        } else {
          devHtml = '<span class="muted">高于下限 ' + fmtSignedPp(r.deviation_pp, 2) + '</span><div class="cell-sub">不低于 10% 即可，不卖</div>';
        }
      } else {
        rule = '目标 ' + Math.round(r.target_weight * 100) + '% · 季度再平衡';
        var diff = r.diff_amount == null ? 0 : r.diff_amount;
        if (!(total > 0)) devHtml = '<span class="muted">—</span>';
        else if (Math.abs(diff) <= 1) devHtml = '<span class="muted">接近目标（' + fmtSignedPp(r.deviation_pp) + '）</span>';
        else if (diff > 0) devHtml = '<span class="badge amber">超配 +¥' + fmtMoney(diff) + '</span><div class="cell-sub">季度窗口再平衡卖出，偏离 ' + fmtSignedPp(r.deviation_pp) + '</div>';
        else devHtml = '<span class="badge blue">低配 −¥' + fmtMoney(-diff) + '</span><div class="cell-sub">季度窗口再平衡补足，偏离 ' + fmtSignedPp(r.deviation_pp) + '</div>';
      }
      html += '<tr><td><div class="cell-main">' + esc(r.label) + '</div><div class="cell-sub">' + esc(r.role || '') + '</div></td>'
        + '<td>' + rule + '</td>'
        + '<td class="num">¥' + fmtMoney(r.amount) + '</td>'
        + '<td><b>' + fmtPct(r.weight, 2) + '</b>' + weightBar(r.weight, r.target_weight && Math.abs(r.weight - r.target_weight) > 0.02 ? 'amber' : '') + '</td>'
        + '<td>' + devHtml + '</td></tr>';
    });
    ['ammo_index', 'ammo_active', 'ammo_cash'].forEach(function (b) {
      var r = rowBy[b];
      if (!r) return;
      html += '<tr><td><div class="cell-main">' + esc(r.label) + '</div><div class="cell-sub">' + esc(BUCKET_ADVICE[b] || '') + '</div></td>'
        + '<td>' + (b === 'ammo_index' ? '高估分 6 周卖出 · 低估按档加仓（见第三、四节）' : (b === 'ammo_active' ? '不自动买卖，涨跌都算已用权益' : '定投 / 补仓 / 补足债券底仓的资金来源')) + '</td>'
        + '<td class="num">¥' + fmtMoney(r.amount) + '</td>'
        + '<td>' + fmtPct(r.weight, 2) + weightBar(r.weight, '') + '</td>'
        + '<td><span class="muted">不计目标偏离</span></td></tr>';
    });
    html += '<tr class="row-ammo"><td><b>弹药合计</b> <span class="tag">参考 60%</span></td><td>灵活仓 · 不做季度平衡</td>'
      + '<td class="num"><b>¥' + fmtMoney(ammo.amount) + '</b></td>'
      + '<td><b>' + fmtPct(ammo.weight, 2) + '</b>' + weightBar(ammo.weight, '') + '</td>'
      + '<td>较参考 ' + fmtSignedPp(ammo.deviation_pp, 1) + '<div class="cell-sub">参考值不强制；弹药内部指数/主动/现金不设目标</div></td></tr>';
    html += '</tbody></table></div>';

    // 季度再平衡
    var done = st.settings.quarter_done === q.quarter;
    var qBadge;
    if (q.due) qBadge = '<span class="badge ' + (done ? 'green' : 'amber') + '">' + esc(q.window) + (done ? ' · 本季已标记完成' : '') + '</span>';
    else qBadge = '<span class="badge gray">' + esc(q.window || '不在窗口') + '</span>';
    html += '<div class="subcard"><div class="sec-head" style="margin-bottom:6px"><div><h3>季度再平衡参考</h3>'
      + '<p class="note">红利低波目标 20%、自由现金流 5%、国证价值100 5%（偏离超过 ¥1 调回目标）；债券底仓下限 10%（只补不卖）；弹药不参与平衡。季末最后 14 天或新季前 10 天为提示窗口；实际调仓后请手动修改持仓，本模块不自动交易固定仓。</p></div>'
      + '<div>' + qBadge + '</div></div>';
    if (!(rb.rows && rb.rows.length)) {
      html += '<div class="inline-empty">' + (total > 0 ? '按当前持仓与总资产，固定仓没有需要再平衡的偏离（超过 ¥1）；债券底仓也不低于 10%。' : '还没有计入市值的持仓，先添加持仓。') + '</div>';
    } else {
      html += '<div class="table-wrap"><table><thead><tr><th>操作</th><th>类别</th><th class="num">金额</th><th>说明</th></tr></thead><tbody>';
      rb.rows.forEach(function (r) {
        if (r.side === 'sell') {
          html += '<tr><td><span class="badge red">卖出</span></td><td>' + esc(r.label) + '</td><td class="num">¥' + fmtMoney(r.amount) + '</td><td>' + esc(r.reason) + (r.holding_ids && r.holding_ids.length ? ' · 涉及 ' + r.holding_ids.length + ' 只持仓' : ' · 当前该类无持仓（仅虚拟平衡）') + '</td></tr>';
        } else {
          var unfilled = r.unfilled || 0;
          var tag = r.amount > 0 ? '<span class="badge green">买入</span>' : '<span class="badge amber">资金不足</span>';
          html += '<tr><td>' + tag + '</td><td>' + esc(r.label) + '</td><td class="num">' + (r.amount > 0 ? '¥' + fmtMoney(r.amount) : '—') + '</td><td>' + esc(r.reason) + (unfilled > 0 ? '<div class="cell-sub">未满足 ¥' + fmtMoney(unfilled) + '（' + (r.amount > 0 ? '部分满足' : '未买入') + '）</div>' : '') + '</td></tr>';
        }
      });
      html += '</tbody></table></div>';
    }
    html += '<div class="rebal-foot">可用资金：弹药现金 <b>¥' + fmtMoney(rb.cash_available) + '</b> + 计划卖出 <b>¥' + fmtMoney(rb.sells_total) + '</b> = <b>¥' + fmtMoney(rb.funding_total) + '</b>；计划买入 <b>¥' + fmtMoney(rb.buys_total) + '</b>；剩余弹药现金 <b>¥' + fmtMoney(rb.cash_remaining) + '</b>' + (rb.unfunded_total > 0.005 ? '；资金不足未满足 <b>¥' + fmtMoney(rb.unfunded_total) + '</b>' : '') + '。</div>';
    if (q.due) {
      html += '<div class="form-actions" style="margin-top:10px">';
      if (done) html += '<button type="button" class="btn ghost small" data-action="quarter-reopen">重新打开本季再平衡</button>';
      else html += '<button type="button" class="btn primary small" data-action="quarter-done">标记本季（' + esc(q.quarter) + '）已再平衡完成</button>';
      html += '</div>';
    }
    html += '</div>';
    $('#secOverview').innerHTML = html;
  }

  // ------------------------------------------------------------------ 二、当前操作提醒
  function renderSignals() {
    var v = S.view, sigs = v.signals || [];
    var html = sectionHead('二、本周操作提醒', '只针对「弹药·已投指数」的持仓与定投计划：按本周数据基准的 10 年综合估值分位 p 给信号；固定仓（红利/现金流/价值100/债）按季度再平衡，不在本节。', '');
    if (!sigs.length) {
      html += '<div class="empty">还没有需要跟踪的指数（弹药·已投指数持仓 / 定投计划 / 卖出计划）。<br><button type="button" class="btn primary small" data-action="open-add-holding">＋ 添加持仓</button></div>';
      $('#secSignals').innerHTML = html;
      return;
    }
    sigs.forEach(function (s) {
      var cls = SIGNAL_CLASS[s.status] || 'gray';
      var heldText = (s.holdings && s.holdings.length)
        ? s.holdings.map(function (h) { return esc(h.name) + ' ¥' + fmtMoney(h.value); }).join('、')
        : '暂无对应持仓';
      var btn = '';
      if (s.status === 'sell_pending') {
        btn = '<button type="button" class="btn small danger" data-action="sell-confirm" data-index="' + esc(s.index_code) + '">记录本周已卖 ¥' + fmtMoney(s.slice) + '</button>';
      } else if (s.status === 'buy' && !s.has_plan) {
        btn = '<button type="button" class="btn small primary" data-action="new-plan-for-index" data-index="' + esc(s.index_code) + '">新建定投计划</button>';
      }
      html += '<div class="signal-item"><div class="signal-main">'
        + '<div class="signal-title"><b>' + esc(s.index_name) + '</b><span class="code">' + esc(s.index_code) + '</span>'
        + (s.type ? '<span class="tag">' + esc(s.type) + '</span>' : '')
        + '<span class="badge ' + cls + '">' + esc(s.status_label) + '</span></div>'
        + '<div class="signal-msg">' + esc(s.message) + '</div>'
        + '<div class="signal-meta">估值日 ' + esc(s.valuation_date || '—') + ' · 10 年综合分位 ' + (s.comp_pct != null ? Number(s.comp_pct).toFixed(2) : '—') + (s.fresh ? '' : ' · 数据缺失/过期')
        + ' · 对应持仓：' + heldText + '</div>'
        + '</div><div class="signal-act">' + btn + '</div></div>';
    });
    $('#secSignals').innerHTML = html;
  }

  // ------------------------------------------------------------------ 三、定投计划
  function renderPlans() {
    var v = S.view, u = v.unit, plans = v.plans || [];
    var html = sectionHead('三、定投计划（仅「弹药·已投指数」）', '按周信号执行：p≤5 买 5 份、≤10 买 3 份、≤15 买 2 份、≤20 买 1 份；>20 不买；首次 p≥80 记该指数当前市值 S，之后每周参考卖 S/6、共 6 周。周金额四舍五入到 10 元；每个数据基准周每个计划只自动记一次。', '<button type="button" class="btn small primary" data-action="open-plan-modal">＋ 新建定投计划</button>');

    html += '<div class="unit-strip"><b>每份基准 U = ' + (u.unit > 0 ? '¥' + fmtMoney(u.unit_display) : '—') + '</b> <span class="muted">'
      + (u.source === 'override' ? '（自定义覆盖）' : '（' + esc(u.formula) + (u.a0 > 0 ? '，A0 = ¥' + fmtMoney(u.a0) : '，尚未设置 A0') + '）') + '</span>';
    html += '<div>档位：' + (u.tiers || []).map(function (t) {
      return '<span class="tier-chip">' + esc(t.label) + ' → ' + t.k + ' 份 · ¥' + fmtMoney(t.raw) + ' → ¥' + fmtMoney(t.amount, 0) + '</span>';
    }).join('') + '</div>';
    html += '<div class="muted small">定投资金来源可选「外部资金（每月结余）」或「弹药现金」；A0 只用来决定每份金额，不是自动扣款。当前数据基准：' + esc(v.data.asof || '—') + '。</div></div>';

    if (!plans.length) {
      html += '<div class="empty">还没有定投计划。先在「我的持仓」里添加「弹药·已投指数」基金并绑定跟踪指数，再新建计划；或者从下方「低估行业/宽基推荐」直接填表。<br><button type="button" class="btn primary small" data-action="open-plan-modal">＋ 新建定投计划</button></div>';
      $('#secPlans').innerHTML = html;
      return;
    }

    html += '<div class="table-wrap"><table class="plans-table"><thead><tr><th>基金 / 指数</th><th>当前分位</th><th>档位</th><th class="num">本周定投额</th><th>资金来源</th><th>本周状态</th><th>操作</th></tr></thead><tbody>';
    plans.forEach(function (p) {
      var cls = PLAN_CLASS[p.week_status] || 'gray';
      var src = p.source === 'ammo' ? '弹药现金' : '外部资金';
      if (p.source === 'ammo') {
        var ah = ((S.state && S.state.holdings) || []).find(function (h) { return h.id === p.ammo_holding_id; });
        src = '弹药·' + (ah ? esc(ah.name) : (p.ammo_holding_id ? '指定持仓' : '按现金比例'));
      }
      var amountCell = '—';
      if (p.active && p.fresh && p.k > 0) {
        amountCell = '<b>¥' + fmtMoney(p.amount, 0) + '</b><div class="cell-sub">' + fmtMoney(p.raw_amount) + ' 元 → ' + fmtMoney(p.amount, 0) + ' 元</div>';
      } else if (p.active && p.fresh && p.k === 0) {
        amountCell = '<span class="muted">0 元</span>';
      }
      html += '<tr' + (p.active ? '' : ' class="row-dim"') + '>'
        + '<td><div class="cell-main">' + esc(p.fund_name) + '</div><div class="cell-sub"><span class="code">' + esc(p.fund_code) + '</span> → ' + esc(p.index_name) + ' <span class="code">' + esc(p.index_code) + '</span></div></td>'
        + '<td>' + (p.p != null ? '<b>' + Number(p.p).toFixed(2) + '</b>' : '—') + (p.valuation_date ? '<div class="cell-sub">' + esc(p.valuation_date) + '</div>' : '') + '</td>'
        + '<td>' + (p.active ? (p.k > 0 ? p.k + ' 份' : '0 份') : '—') + '</td>'
        + '<td class="num">' + amountCell + '</td>'
        + '<td>' + (p.source === 'ammo' ? esc(src) : '外部资金') + '</td>'
        + '<td class="status-cell"><span class="badge ' + cls + '">' + esc(p.week_label || '—') + '</span><div class="plan-msg">' + esc(p.message || '') + '</div></td>'
        + '<td class="nowrap"><button type="button" class="btn small ghost" data-action="plan-toggle" data-id="' + esc(p.id) + '">' + (p.active ? '暂停' : '启用') + '</button> '
        + '<button type="button" class="btn small danger" data-action="plan-delete" data-id="' + esc(p.id) + '">删除</button></td></tr>';
    });
    html += '</tbody></table></div>';
    $('#secPlans').innerHTML = html;
  }

  // ------------------------------------------------------------------ 四、我的持仓
  function renderHoldings() {
    var v = S.view, a = v.allocation, hs = a.holdings || [];
    var uniMap = {};
    (v.universe || []).forEach(function (u) { uniMap[u.code] = u; });
    var html = sectionHead('四、我的持仓', '基金按「份额 × 最新单位净值」估值；现金按金额。建议每类固定仓最多 1 只；同一指数在「弹药·已投指数」下最多 1 只，多只时信号按该指数合计。', '<button type="button" class="btn small primary" data-action="open-add-holding">＋ 添加持仓</button>');
    if (!hs.length) {
      html += '<div class="empty">还没有持仓。添加基金代码和份额/金额后，页面会按最新净值估值并检查分位。<br><button type="button" class="btn primary small" data-action="open-add-holding">＋ 添加持仓</button></div>';
      $('#secHoldings').innerHTML = html;
      return;
    }
    html += '<div class="table-wrap"><table><thead><tr><th>名称 / 代码</th><th>分类</th><th>跟踪指数</th><th class="num">份额 / 金额</th><th class="num">最新净值</th><th class="num">市值</th><th>占比</th><th>操作</th></tr></thead><tbody>';
    hs.forEach(function (h) {
      var idx = h.index_code ? uniMap[h.index_code] : null;
      var idxCell = '—';
      if (h.bucket === 'ammo_index') {
        idxCell = h.index_code ? (idx ? esc(idx.name) + ' <span class="code">' + esc(idx.code) + '</span>' : '<span class="badge amber">指数不在估值库：' + esc(h.index_code) + '</span>') : '<span class="badge amber">未绑定</span>';
      }
      html += '<tr><td><div class="cell-main">' + esc(h.name) + '</div><div class="cell-sub">' + (h.kind === 'cash' ? '现金 / 手工金额' : '<span class="code">' + esc(h.code) + '</span> · 场外基金') + '</div></td>'
        + '<td><span class="tag">' + esc(h.bucket_label) + '</span></td>'
        + '<td>' + idxCell + '</td>'
        + '<td class="num">' + (h.kind === 'cash' ? '—' : fmtShares(h.shares) + ' 份') + '</td>'
        + '<td class="num">' + (h.kind === 'cash' ? '—' : fmtNav(h.nav) + (h.nav_date ? '<div class="cell-sub">' + esc(h.nav_date) + '</div>' : '')) + '</td>'
        + '<td class="num">' + (h.value == null ? '<span class="badge amber">缺净值</span>' : '<b>¥' + fmtMoney(h.value) + '</b>') + '</td>'
        + '<td>' + (h.weight == null ? '—' : fmtPct(h.weight, 2) + weightBar(h.weight, '')) + '</td>'
        + '<td class="nowrap"><button type="button" class="btn small ghost" data-action="holding-edit" data-id="' + esc(h.id) + '">编辑</button> '
        + '<button type="button" class="btn small danger" data-action="holding-delete" data-id="' + esc(h.id) + '">删除</button></td></tr>';
    });
    html += '</tbody></table></div>';
    $('#secHoldings').innerHTML = html;
  }

  // ------------------------------------------------------------------ 五、低估推荐
  function renderRecs() {
    var v = S.view, rec = v.recommendations || {};
    var cands = rec.candidates || [];
    var b = rec.bands || {};
    var html = sectionHead('五、低估行业 / 宽基推荐', '这是「从弹药里新建仓」的候选：A 股行业 + 宽基、近 10 年历史、估值日期新鲜、10 年综合分位 ≤ 20；同一指数只列 1 只参考场外基金（优先 A 类、开放申购、低费率、规模大）。是否为按规则建仓由你决定。', '');
    html += '<div class="rec-chips">'
      + '<span class="chip">样本 <b>' + (rec.universe_n || 0) + '</b> 只 A 股行业/宽基</span>'
      + '<span class="chip">符合 ≤20 <b>' + (rec.n || 0) + '</b> 只</span>'
      + '<span class="chip">≤5：<b>' + (b.le5 || 0) + '</b></span>'
      + '<span class="chip">≤10：<b>' + (b.le10 || 0) + '</b></span>'
      + '<span class="chip">≤15：<b>' + (b.le15 || 0) + '</b></span>'
      + '<span class="chip">≤20：<b>' + (b.le20 || 0) + '</b></span></div>';
    if (!cands.length) {
      html += '<div class="empty">当前没有满足条件的低估 A 股行业/宽基（近 10 年综合分位 ≤ 20 且估值新鲜）。</div>';
      $('#secRecs').innerHTML = html;
      return;
    }
    var showAll = UI.recAll || cands.length <= REC_LIMIT;
    var list = showAll ? cands : cands.slice(0, REC_LIMIT);
    html += '<div class="table-wrap"><table><thead><tr><th>#</th><th>指数 / 类型</th><th class="num">10年综合分位</th><th class="num">档位 · 参考周金额</th><th>参考场外基金（限 1 只）</th><th>操作</th></tr></thead><tbody>';
    list.forEach(function (c) {
      var f = c.fund;
      var fundHtml;
      if (f) {
        var fee = f.fee_total != null ? (Number(f.fee_total) * 100).toFixed(2) + '%/年' : '费率 —';
        var scale = f.scale_yi != null ? Number(f.scale_yi).toFixed(2) + ' 亿' : '规模 —';
        var pstat = f.suspended ? '暂停申购' : (f.purchase_status || '申购状态未标注');
        fundHtml = '<div class="rec-fund"><div class="fname">' + esc(f.name) + ' <span class="code">' + esc(f.code) + '</span>' + (f.cls ? ' <span class="tag">' + esc(f.cls) + '</span>' : '') + '</div>'
          + '<div class="fmeta">综合费率 ' + fee + ' · 规模 ' + scale + ' · ' + esc(pstat) + '</div></div>';
      } else {
        fundHtml = '<span class="muted">暂无场外候选</span>';
      }
      var amountTxt = (c.amount > 0 ? '¥' + fmtMoney(c.amount, 0) + '/周' : '未设 U');
      var tagCls = c.k >= 5 ? 'red' : (c.k >= 3 ? 'amber' : (c.k >= 2 ? 'blue' : 'gray'));
      html += '<tr><td class="rec-rank">' + c.rank + '</td>'
        + '<td><div class="cell-main">' + esc(c.name) + ' ' + (c.held ? '<span class="badge blue">已持有</span>' : '') + '</div>'
        + '<div class="cell-sub"><span class="code">' + esc(c.code) + '</span> ' + esc(c.type || '') + ' · ' + esc(c.group || '') + (c.history_label ? ' · ' + esc(c.history_label) : '') + '</div></td>'
        + '<td class="num"><b>' + Number(c.comp_pct).toFixed(2) + '</b><div class="cell-sub">' + esc(c.valuation_date || '') + '</div></td>'
        + '<td class="num"><span class="badge ' + tagCls + '">' + c.k + ' 份</span><div class="cell-sub">' + amountTxt + '（' + fmtMoney(c.raw_amount) + ' 圆整）</div></td>'
        + '<td>' + fundHtml + '</td>'
        + '<td><button type="button" class="btn small ghost" data-action="rec-fill" data-code="' + esc(c.code) + '">填入持仓表单</button></td></tr>';
    });
    html += '</tbody></table></div>';
    if (cands.length > REC_LIMIT) {
      html += '<div style="margin-top:8px"><button type="button" class="btn small ghost" data-action="toggle-recs">' + (UI.recAll ? '收起，只显示前 ' + REC_LIMIT + ' 只' : '展开全部 ' + cands.length + ' 只') + '</button></div>';
    }
    $('#secRecs').innerHTML = html;
  }

  // ------------------------------------------------------------------ 六、交易记录
  function tradeDetail(t) {
    if (t.kind === 'sell_confirm') {
      var parts = (t.details || []).map(function (d) {
        var sh = d.shares_delta != null ? Math.abs(d.shares_delta) : d.shares;
        return esc(d.fund_name || d.name || '') + ' 卖 ¥' + fmtMoney(d.amount) + '（' + fmtMoney(sh, 2) + ' 份 @ ' + fmtNav(d.nav) + (d.nav_date ? '，' + esc(d.nav_date) + ' 净值' : '') + '）';
      });
      var to = (t.meta || {}).proceeds_to;
      return parts.join('；') + (to ? '<div class="cell-sub">回款转入：' + esc(to) + '</div>' : '');
    }
    var m = t.meta || {};
    return '净值日 ' + esc(t.nav_date || '') + ' · 净值 ' + fmtNav(t.nav) + ' · 金额 ¥' + fmtMoney(t.amount) + '<div class="cell-sub">' + esc(m.fund_name || '') + '（' + esc(m.fund_code || '') + '）'
      + (m.partial ? ' · 弹药不足，按可用金额买入' : '') + '</div>';
  }

  function renderTrades() {
    var v = S.view, trades = v.trades || [];
    var html = sectionHead('六、交易记录', '只记录自动定投（弹药·已投指数 · 定投计划）和高估卖出确认，可撤销；手动改持仓不会产生流水。', '');
    if (!trades.length) {
      html += '<div class="empty">还没有自动定投或高估卖出记录。</div>';
      $('#secTrades').innerHTML = html;
      return;
    }
    html += '<div class="table-wrap"><table><thead><tr><th>时间</th><th>类型</th><th>说明</th><th class="num">金额</th><th>份额 / 净值明细</th><th>操作</th></tr></thead><tbody>';
    trades.forEach(function (t) {
      var isSell = t.kind === 'sell_confirm';
      var tag = isSell ? '<span class="badge red">高估卖出</span>' : '<span class="badge green">自动定投</span>';
      html += '<tr' + (t.reverted ? ' class="row-dim"' : '') + '>'
        + '<td class="nowrap">' + esc(fmtTime(t.at)) + '</td>'
        + '<td>' + tag + (t.reverted ? ' <span class="badge gray">已撤销</span>' : '') + '</td>'
        + '<td>' + esc(t.description || '') + '</td>'
        + '<td class="num">¥' + fmtMoney(t.amount) + '</td>'
        + '<td>' + tradeDetail(t) + '</td>'
        + '<td>' + (t.reverted ? '<span class="muted">—</span>' : '<button type="button" class="btn small danger" data-action="trade-undo" data-id="' + esc(t.id) + '">撤销</button>') + '</td></tr>';
    });
    html += '</tbody></table></div>';
    $('#secTrades').innerHTML = html;
  }

  // ------------------------------------------------------------------ 七、设置与数据
  function renderSettings() {
    var v = S.view, st = S.state, s = st.settings || {}, d = v.data || {};
    var u = v.unit;
    var html = sectionHead('七、设置与数据', 'A0 用来计算每份金额（只影响信号展示与定投计算，不自动扣款）；自定义 U 留空则按公式。本地模块数据保存在仓库的 data/portfolio_account.json 与 data/cache/portfolio_nav/（均被 git 忽略），不会入库。', '');
    html += '<div class="settings-grid">';
    html += '<div class="form-card"><h3>定投金额设置</h3>'
      + '<div class="form-row"><label>A0 · 启用时总资产（元）</label><input id="setA0" type="number" step="0.01" min="0" value="' + (Number(s.initial_asset) > 0 ? esc(s.initial_asset) : '') + '" placeholder="例如 100000"></div>'
      + '<div class="form-row"><label>自定义每份基数 U（元，留空=按公式）</label><input id="setU" type="number" step="0.01" min="0" value="' + (s.unit_override != null ? esc(s.unit_override) : '') + '" placeholder="留空则 U = A0 × 0.5% × 12 / 52"></div>'
      + '<p class="form-hint" id="setPreview">当前：每份 U = ' + (u.unit > 0 ? '¥' + fmtMoney(u.unit_display) : '—') + '（' + esc(u.source === 'override' ? '自定义覆盖' : u.formula) + '）。周金额按 10 元一档四舍五入。</p>'
      + '<button type="button" class="btn primary small" data-action="save-settings">保存设置</button></div>';
    html += '<div class="form-card"><h3>数据与同步</h3><ul class="kv">'
      + '<li><span>估值数据基准（web/data.js asof）</span><b>' + esc(d.asof || '—') + '</b></li>'
      + '<li><span>data.js 更新时间</span><b>' + esc(fmtTime(d.mtime)) + '</b></li>'
      + '<li><span>估值库指数数量</span><b>' + (d.n_indices || 0) + ' 只</b></li>'
      + '<li><span>页面最近同步</span><b>' + (S.lastSync ? esc(fmtTime(S.lastSync)) : '—') + '</b></li>'
      + '<li><span>净值缓存有效期</span><b>' + esc(s.nav_ttl_hours != null ? s.nav_ttl_hours : 3) + ' 小时（自动）</b></li>'
      + '</ul>'
      + '<div class="inline"><button type="button" class="btn ghost small" data-action="sync">立即同步</button>'
      + '<button type="button" class="btn ghost small" data-action="force-nav">强制刷新净值</button></div>'
      + '<p class="form-hint">页面打开时同步一次，之后每 5 分钟自动同步一次（只拉 data.js 与过期净值，不会重复记账）。净值来自天天基金「pingzhongdata」的单位净值，非复权；申购费/赎回费与现金分红不自动入账，有分红/拆分请手动改份额（或用「按市值折算」）。</p></div>';
    html += '</div>';
    html += '<div class="disclaimer">' + esc(v.disclaimer || '历史业绩不代表未来，不构成投资建议。') + ' 本页面是本地记账与规则参考，不改变生产评分、榜单与导出；所有交易请以基金公司确认单为准。</div>';
    $('#secSettings').innerHTML = html;
  }

  // ------------------------------------------------------------------ Modal 通用
  function openModal(html) {
    $('#modalBody').innerHTML = html;
    $('#modal').classList.remove('hidden');
  }
  function closeModal() {
    $('#modal').classList.add('hidden');
    $('#modalBody').innerHTML = '';
    UI.modal = null;
  }

  // ------------------------------------------------------------------ 添加 / 编辑持仓
  function lookupHtml(lk) {
    if (!lk || !lk.code) return '输入 6 位基金代码后点「识别」获取名称与最新净值（也可直接手填名称）。';
    if (lk.nav != null) return '已识别：' + lk.name + ' · 最新净值 ' + fmtNav(lk.nav) + '（' + (lk.nav_date || '—') + '）';
    if (lk.name) return '已识别：' + lk.name + '（最新净值保存时会自动拉取）';
    return '基金 ' + lk.code + '（尚未识别）';
  }

  function openHoldingModal(holdingId, prefill) {
    var hs = (S.state && S.state.holdings) || [];
    var existing = holdingId ? hs.find(function (h) { return h.id === holdingId; }) : null;
    var pf = prefill || {};
    var h = existing || {
      kind: pf.kind || 'fund', code: pf.code || '', name: pf.name || '', bucket: pf.bucket || 'ammo_active',
      shares: null, amount: null, index_code: pf.index_code || '', note: ''
    };
    var kind = (h.kind === 'cash' || (h.kind !== 'fund' && !h.code)) ? 'cash' : 'fund';
    var lookup = (kind === 'fund' && h.code) ? { code: h.code, name: h.name || '', nav: null, nav_date: null } : null;
    UI.modal = { type: 'holding', id: holdingId || null, lookup: lookup };

    var buckets = (S.view && S.view.buckets) || [];
    var bucketOpts = buckets.map(function (b) {
      return '<option value="' + esc(b.bucket) + '"' + (b.bucket === h.bucket ? ' selected' : '') + '>' + esc(b.label) + '</option>';
    }).join('');
    var uni = (S.view && S.view.universe) || [];
    var indexOpts = '<option value="">未绑定（不产生买卖信号）</option>' + uni.map(function (x) {
      return '<option value="' + esc(x.code) + '"' + (x.code === (h.index_code || '') ? ' selected' : '') + '>' + esc(x.name) + '（' + esc(x.code) + '）· ' + esc(x.type || '') + ' · 分位 ' + (x.comp_pct != null ? Number(x.comp_pct).toFixed(1) : '—') + '</option>';
    }).join('');

    openModal([
      '<h3>' + (existing ? '编辑持仓' : '添加持仓') + '</h3>',
      '<div class="seg">',
      '<label><input type="radio" name="hf_kind" value="fund"' + (kind === 'fund' ? ' checked' : '') + '> 场外基金（按份额）</label>',
      '<label><input type="radio" name="hf_kind" value="cash"' + (kind === 'cash' ? ' checked' : '') + '> 现金 / 手工金额</label>',
      '</div>',
      '<div id="hf_fund_fields">',
      '<div class="form-row"><label>基金代码</label><div class="inline"><input id="hf_code" type="text" inputmode="numeric" maxlength="6" placeholder="6位数字，如 025497" value="' + esc(h.code || '') + '"><button type="button" class="btn ghost small" data-action="lookup-fund">识别</button></div><div id="hf_lookup" class="form-hint">' + esc(lookupHtml(lookup)) + '</div></div>',
      '<div class="form-row"><label>基金名称</label><input id="hf_name" type="text" maxlength="60" placeholder="识别后自动填入" value="' + esc(h.name || '') + '"></div>',
      '<div class="form-row two"><div><label>持有份额</label><input id="hf_shares" type="number" step="0.0001" min="0" placeholder="按份额" value="' + (existing && kind === 'fund' && h.shares != null ? esc(h.shares) : '') + '"></div>'
        + '<div><label>或按市值折算（元）</label><input id="hf_value" type="number" step="0.01" min="0" placeholder="填金额则按最新净值折算份额"></div></div>',
      '<p class="form-hint">估值用最新单位净值（不含分红再投）；有分红/拆分请直接改份额，或在右侧填当前市值重新折算。两者都填时以「按市值折算」为准。</p>',
      '</div>',
      '<div id="hf_cash_fields">',
      '<div class="form-row"><label>名称</label><input id="hf_cashname" type="text" maxlength="40" placeholder="如 弹药现金 / 货币基金" value="' + esc(h.kind === 'cash' ? (h.name || '') : '') + '"></div>',
      '<div class="form-row"><label>金额（元）</label><input id="hf_amount" type="number" step="0.01" min="0" value="' + (h.kind === 'cash' && h.amount != null ? esc(h.amount) : '') + '"></div>',
      '</div>',
      '<div class="form-row two"><div><label>分类</label><select id="hf_bucket">' + bucketOpts + '</select></div>'
        + '<div id="hf_index_wrap"><label>跟踪指数（弹药·已投指数需要）</label><select id="hf_index">' + indexOpts + '</select></div></div>',
      '<div class="form-row"><label>备注（可选）</label><input id="hf_note" type="text" maxlength="80" value="' + esc(h.note || '') + '"></div>',
      '<div class="form-actions"><button type="button" class="btn primary" data-action="holding-save">保存</button><button type="button" class="btn ghost" data-action="modal-close">取消</button></div>'
    ].join(''));
    updateHoldingModalFields();
  }

  function updateHoldingModalFields() {
    var box = $('#modalBody');
    if (!box) return;
    var kindEl = box.querySelector('input[name="hf_kind"]:checked');
    var kind = kindEl ? kindEl.value : 'fund';
    var bucketEl = box.querySelector('#hf_bucket');
    var bucket = bucketEl ? bucketEl.value : '';
    var ff = box.querySelector('#hf_fund_fields'), cf = box.querySelector('#hf_cash_fields'), iw = box.querySelector('#hf_index_wrap');
    if (ff) ff.classList.toggle('hidden', kind !== 'fund');
    if (cf) cf.classList.toggle('hidden', kind !== 'cash');
    if (iw) iw.classList.toggle('hidden', bucket !== 'ammo_index');
  }

  async function lookupForModal() {
    var box = $('#modalBody');
    if (!box) return;
    var codeEl = box.querySelector('#hf_code');
    var lkEl = box.querySelector('#hf_lookup');
    var code = (codeEl ? codeEl.value : '').trim();
    if (!/^\d{6}$/.test(code)) { toast('请输入 6 位基金代码', 'err'); return; }
    if (lkEl) lkEl.textContent = '识别中…';
    try {
      var j = await api('/api/fund?code=' + encodeURIComponent(code));
      var lk = { code: code, name: j.name || code, nav: j.nav, nav_date: j.nav_date };
      if (UI.modal) UI.modal.lookup = lk;
      var nameEl = box.querySelector('#hf_name');
      if (nameEl && (!nameEl.value.trim() || /^\d{6}$/.test(nameEl.value.trim()))) nameEl.value = lk.name;
      if (lkEl) lkEl.textContent = lookupHtml(lk) + (j.refresh_error ? '（刷新失败，使用缓存）' : '');
    } catch (err) {
      var msg = err && err.message ? err.message : String(err);
      if (lkEl) lkEl.textContent = '识别失败：' + msg;
      toast('识别失败：' + msg, 'err');
    }
  }

  async function saveHoldingFromModal() {
    var box = $('#modalBody');
    if (!box) return;
    var mode = UI.modal || { type: 'holding', id: null, lookup: null };
    var kindEl = box.querySelector('input[name="hf_kind"]:checked');
    var kind = kindEl ? kindEl.value : 'fund';
    var bucketEl = box.querySelector('#hf_bucket');
    var bucket = bucketEl ? bucketEl.value : 'ammo_cash';
    var noteEl = box.querySelector('#hf_note');
    var note = noteEl ? (noteEl.value || '').trim() : '';
    var id = mode.id || newId('h');
    var holding;

    if (kind === 'cash') {
      var cashName = (box.querySelector('#hf_cashname').value || '').trim() || '现金/手工金额';
      var amount = parseNum(box.querySelector('#hf_amount').value);
      if (amount == null || amount < 0) { toast('金额需为 ≥0 的数字', 'err'); return; }
      holding = { id: id, kind: 'cash', code: '', name: cashName.slice(0, 60), bucket: bucket, shares: null, amount: Math.round(amount * 100) / 100, index_code: null, note: note };
    } else {
      var code = (box.querySelector('#hf_code').value || '').trim();
      if (!/^\d{6}$/.test(code)) { toast('基金代码需为 6 位数字', 'err'); return; }
      var lk = mode.lookup;
      if (!lk || lk.code !== code || !lk.name || lk.nav == null) {
        var j = await api('/api/fund?code=' + encodeURIComponent(code));
        lk = { code: code, name: j.name || (lk && lk.code === code && lk.name) || code, nav: j.nav, nav_date: j.nav_date };
      }
      var nameInput = (box.querySelector('#hf_name').value || '').trim();
      var name = (nameInput && !/^\d{6}$/.test(nameInput)) ? nameInput : (lk.name || code);
      var sharesRaw = parseNum(box.querySelector('#hf_shares').value);
      var valueRaw = parseNum(box.querySelector('#hf_value').value);
      var shares;
      if (valueRaw != null) {
        if (valueRaw < 0) { toast('按市值折算需为 ≥0 的数字', 'err'); return; }
        if (!(lk.nav > 0)) { toast('该基金缺少最新净值，无法按市值折算；请改填持有份额', 'err'); return; }
        shares = valueRaw / lk.nav;
      } else if (sharesRaw != null) {
        if (sharesRaw < 0) { toast('份额需为 ≥0 的数字', 'err'); return; }
        shares = sharesRaw;
      } else {
        toast('请填写持有份额，或填写市值按最新净值折算', 'err');
        return;
      }
      shares = Math.round(shares * 1e6) / 1e6;
      var indexSel = box.querySelector('#hf_index');
      var indexCode = bucket === 'ammo_index' && indexSel ? (indexSel.value || null) : null;
      holding = { id: id, kind: 'fund', code: code, name: name.slice(0, 60), bucket: bucket, shares: shares, amount: null, index_code: indexCode, note: note };
    }

    var nextHoldings = (S.state.holdings || []).slice();
    var pos = nextHoldings.findIndex(function (x) { return x.id === id; });
    if (pos >= 0) nextHoldings[pos] = holding; else nextHoldings.push(holding);

    var removed = [];
    var nextPlans = (S.state.plans || []).filter(function (p) {
      if (p.holding_id !== id) return true;
      if (holding.bucket === 'ammo_index' && holding.index_code && p.index_code === holding.index_code) return true;
      removed.push(p);
      return false;
    });
    if (pos >= 0 && removed.length) {
      if (!window.confirm('该持仓的分类或跟踪指数已改动，将删除其名下 ' + removed.length + ' 个不再匹配的定投计划，是否继续？')) return;
    }
    var j = await persist({ holdings: nextHoldings, plans: nextPlans });
    if (j) closeModal();
  }

  async function deleteHolding(id) {
    var h = ((S.state && S.state.holdings) || []).find(function (x) { return x.id === id; });
    if (!h) return;
    var affected = ((S.state && S.state.plans) || []).filter(function (p) { return p.holding_id === id; });
    var msg = '删除持仓「' + (h.name || h.code) + '」？';
    if (affected.length) msg += '其名下 ' + affected.length + ' 个定投计划也会一并删除。';
    msg += '已有交易记录保留。';
    if (!window.confirm(msg)) return;
    var nextHoldings = (S.state.holdings || []).filter(function (x) { return x.id !== id; });
    var nextPlans = (S.state.plans || []).filter(function (p) { return p.holding_id !== id; });
    var j = await persist({ holdings: nextHoldings, plans: nextPlans });
    if (j) toast('已删除持仓', 'ok');
  }

  // ------------------------------------------------------------------ 新建定投计划
  function updatePlanModalFields() {
    var src = $('#pl_source');
    var wrap = $('#pl_ammo_wrap');
    if (!src || !wrap) return;
    wrap.classList.toggle('hidden', src.value !== 'ammo');
  }

  function onPlanHoldingChange() {
    var hid = $('#pl_holding') ? $('#pl_holding').value : '';
    var h = ((S.state && S.state.holdings) || []).find(function (x) { return x.id === hid; });
    var sel = $('#pl_index');
    if (!h || !sel) return;
    if (h.index_code) {
      sel.value = h.index_code;
      sel.disabled = true;
    } else {
      sel.disabled = false;
    }
    var hint = $('#pl_index_hint');
    if (hint) hint.textContent = h.index_code ? '该持仓已在「我的持仓」里绑定跟踪指数；如需更换请到持仓里编辑。' : '该持仓尚未绑定指数；在这里选择的指数会在保存时写回该持仓。';
  }

  function openPlanModal(holdingId, opts) {
    opts = opts || {};
    var hs = ((S.state && S.state.holdings) || []).filter(function (h) { return h.bucket === 'ammo_index'; });
    if (!hs.length) {
      toast('还没有「弹药·已投指数」持仓：先添加一只场外基金并绑定跟踪指数', 'err');
      openHoldingModal(null, { bucket: 'ammo_index', index_code: opts.index_code || '' });
      return;
    }
    var selId = holdingId || (opts.index_code ? ((hs.find(function (h) { return h.index_code === opts.index_code; }) || {}).id) : '') || hs[0].id;
    if (!hs.some(function (h) { return h.id === selId; })) selId = hs[0].id;
    var selH = hs.find(function (h) { return h.id === selId; });
    var uni = (S.view && S.view.universe) || [];
    UI.modal = { type: 'plan' };

    var holdingOpts = hs.map(function (h) {
      var idx = uni.find(function (u) { return u.code === h.index_code; });
      return '<option value="' + esc(h.id) + '"' + (h.id === selId ? ' selected' : '') + '>' + esc((h.name || h.code) + (h.code ? '（' + h.code + '）' : '')) + ' · ' + esc(idx ? idx.name : (h.index_code || '未绑定指数')) + '</option>';
    }).join('');
    var preIndex = selH.index_code || opts.index_code || '';
    var indexOpts = '<option value="">请选择跟踪指数</option>' + uni.map(function (x) {
      return '<option value="' + esc(x.code) + '"' + (x.code === preIndex ? ' selected' : '') + '>' + esc(x.name) + '（' + esc(x.code) + '）· ' + esc(x.type || '') + ' · 分位 ' + (x.comp_pct != null ? Number(x.comp_pct).toFixed(1) : '—') + '</option>';
    }).join('');
    var ammoHolds = ((S.state && S.state.holdings) || []).filter(function (h) { return h.bucket === 'ammo_cash'; });
    var ammoOpts = '<option value="">自动按弹药·现金持仓比例扣款</option>' + ammoHolds.map(function (h) {
      return '<option value="' + esc(h.id) + '">' + esc(h.name || h.code || h.id) + '（' + (h.kind === 'cash' ? '¥' + fmtMoney(h.amount) : esc(h.code)) + '）</option>';
    }).join('');

    openModal([
      '<h3>新建定投计划</h3>',
      '<div class="form-row"><label>持仓基金（弹药·已投指数）</label><select id="pl_holding">' + holdingOpts + '</select></div>',
      '<div class="form-row"><label>跟踪指数（估值分位来源）</label><select id="pl_index"' + (preIndex && selH.index_code ? ' disabled' : '') + '>' + indexOpts + '</select><div class="form-hint" id="pl_index_hint"></div></div>',
      '<div class="form-row"><label>定投资金来源</label><select id="pl_source"><option value="external">外部资金（每月结余新增投入）</option><option value="ammo">弹药·债券/现金（从弹药现金里扣）</option></select></div>',
      '<div class="form-row hidden" id="pl_ammo_wrap"><label>优先扣款来源（可选）</label><select id="pl_ammo">' + ammoOpts + '</select></div>',
      '<p class="form-hint">保存后按当前数据基准（' + esc(S.view.data.asof || '—') + '）立即检查本周信号：若 p ≤ 20 且信号日（含）后的净值已公布，会自动把买入记入持仓与交易记录（可在「交易记录」撤销）。同一指数只允许一个进行中的计划；同一指数持有多个基金时，计划只买所选的那一只，高估卖出按该指数合计市值 S 计算。</p>',
      '<div class="form-actions"><button type="button" class="btn primary" data-action="plan-save">保存并应用</button><button type="button" class="btn ghost" data-action="modal-close">取消</button></div>'
    ].join(''));

    $('#pl_source').addEventListener('change', updatePlanModalFields);
    $('#pl_holding').addEventListener('change', function () {
      var hid = $('#pl_holding').value;
      var h = ((S.state && S.state.holdings) || []).find(function (x) { return x.id === hid; });
      var sel = $('#pl_index');
      if (!h || !sel) return;
      if (h.index_code) { sel.value = h.index_code; sel.disabled = true; }
      else { sel.disabled = false; }
      onPlanHoldingChange();
    });
    updatePlanModalFields();
    onPlanHoldingChange();
  }

  async function savePlanFromModal() {
    var hid = $('#pl_holding') ? $('#pl_holding').value : '';
    var h = ((S.state && S.state.holdings) || []).find(function (x) { return x.id === hid; });
    if (!h) { toast('请选择持仓', 'err'); return; }
    if (h.bucket !== 'ammo_index') { toast('只有「弹药·已投指数」持仓可以建定投计划', 'err'); return; }
    var sel = $('#pl_index');
    var indexCode = ((sel && sel.value) || h.index_code || '').trim();
    if (!indexCode) { toast('请选择跟踪指数', 'err'); return; }
    if (h.index_code && h.index_code !== indexCode) { toast('与持仓绑定的跟踪指数不一致，请先编辑持仓', 'err'); return; }
    var uni = (S.view && S.view.universe) || [];
    if (!uni.some(function (u) { return u.code === indexCode; })) { toast('估值库里找不到该指数', 'err'); return; }
    if ((S.state.plans || []).some(function (p) { return p.active && p.index_code === indexCode; })) {
      toast('该指数已有一个进行中的定投计划，同一指数只保留一个', 'err');
      return;
    }
    var source = $('#pl_source').value === 'ammo' ? 'ammo' : 'external';
    var ammoHoldingId = null;
    if (source === 'ammo') {
      var aSel = $('#pl_ammo');
      ammoHoldingId = (aSel && aSel.value) || null;
    }
    var plan = {
      id: newId('p'), holding_id: hid, index_code: indexCode, source: source,
      ammo_holding_id: ammoHoldingId, active: true,
      created_at: new Date().toISOString(), start_asof: (S.view && S.view.data.asof) || '', note: ''
    };
    var nextHoldings = (S.state.holdings || []).slice();
    var pos = nextHoldings.findIndex(function (x) { return x.id === hid; });
    if (pos >= 0 && !nextHoldings[pos].index_code) {
      nextHoldings[pos] = Object.assign({}, nextHoldings[pos], { index_code: indexCode });
    }
    var nextPlans = (S.state.plans || []).slice();
    nextPlans.push(plan);
    var j = await persist({ holdings: nextHoldings, plans: nextPlans });
    if (j) closeModal();
  }

  async function togglePlan(id) {
    var plans = (S.state.plans || []).map(function (p) {
      return p.id === id ? Object.assign({}, p, { active: !p.active }) : p;
    });
    await persist({ plans: plans });
  }

  async function deletePlan(id) {
    var p = ((S.state && S.state.plans) || []).find(function (x) { return x.id === id; });
    if (!p) return;
    if (!window.confirm('删除这个定投计划？已记的交易记录保留。')) return;
    var plans = (S.state.plans || []).filter(function (x) { return x.id !== id; });
    var j = await persist({ plans: plans });
    if (j) toast('已删除定投计划', 'ok');
  }

  // ------------------------------------------------------------------ 高估卖出 / 撤销交易 / 设置 / 备份
  async function confirmSell(indexCode) {
    var s = ((S.view && S.view.signals) || []).find(function (x) { return x.index_code === indexCode; });
    if (!s) return;
    var msg = '记录本周高估卖出：' + s.index_name + '\n第 ' + s.week_no + '/6 周，参考卖出 ¥' + fmtMoney(s.slice) + '（基数 S=¥' + fmtMoney(s.basis) + '，自动按当前持仓比例卖出，回款记入弹药现金，可在交易记录撤销）。\n\n确认已按实际成交执行？';
    if (!window.confirm(msg)) return;
    var j = await api('/api/sell_confirm', { method: 'POST', body: { index_code: indexCode } });
    applyResp(j);
    render();
    if (j.events && j.events.length) toast(j.events[j.events.length - 1], 'ok');
  }

  async function undoTrade(tradeId) {
    var t = ((S.state && S.state.trades) || []).find(function (x) { return x.id === tradeId; });
    if (!t) return;
    if (!window.confirm('撤销这笔交易？\n' + (t.description || '') + '\n金额 ¥' + fmtMoney(t.amount) + '\n持仓份额/金额与弹药扣款（或卖出回款）将反向恢复。')) return;
    var j = await api('/api/trade_undo', { method: 'POST', body: { trade_id: tradeId } });
    applyResp(j);
    render();
    if (j.events && j.events.length) toast(j.events[j.events.length - 1], 'ok');
  }

  async function saveSettings() {
    var a0El = $('#setA0'), uEl = $('#setU');
    var a0 = parseNum(a0El ? a0El.value : '');
    var ovRaw = uEl ? (uEl.value || '').trim() : '';
    var ov = ovRaw === '' ? null : parseNum(ovRaw);
    if (a0 == null || a0 < 0) { toast('A0 需为 ≥0 的数字', 'err'); return; }
    if (ovRaw !== '' && (ov == null || ov <= 0)) { toast('自定义 U 需为 >0 的数字，或留空', 'err'); return; }
    var next = Object.assign({}, S.state.settings, { initial_asset: a0, unit_override: ov });
    UI.settingsDirty = false;
    var j = await persist({ settings: next });
    if (!j) UI.settingsDirty = true;
  }

  async function exportBackup() {
    try {
      var j = await api('/api/export');
      var blob = new Blob([JSON.stringify(j.state, null, 2)], { type: 'application/json' });
      var a = document.createElement('a');
      var d = new Date();
      a.href = URL.createObjectURL(blob);
      a.download = 'portfolio_backup_' + d.getFullYear() + String(d.getMonth() + 1).padStart(2, '0') + String(d.getDate()).padStart(2, '0') + '.json';
      document.body.appendChild(a);
      a.click();
      setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
      toast('已导出备份文件', 'ok');
    } catch (err) {
      toast('导出失败：' + (err && err.message ? err.message : err), 'err');
    }
  }

  function importBackup(file) {
    if (!file) return;
    var reader = new FileReader();
    reader.onload = async function () {
      var parsed;
      try { parsed = JSON.parse(String(reader.result || '')); } catch (e) { toast('导入失败：不是有效的 JSON 文件', 'err'); return; }
      var st = parsed && parsed.state ? parsed.state : parsed;
      if (!st || !Array.isArray(st.holdings)) { toast('导入失败：文件里没有持仓数据', 'err'); return; }
      if (!window.confirm('导入备份会覆盖当前持仓、计划、设置与交易记录，是否继续？')) return;
      try {
        var j = await api('/api/import', { method: 'POST', body: st });
        applyResp(j);
        UI.settingsDirty = false;
        render();
        toast('备份已导入', 'ok');
        if (j.events && j.events.length) toast(j.events[j.events.length - 1], 'ok');
      } catch (err) {
        toast('导入失败：' + (err && err.message ? err.message : err), 'err');
      }
    };
    reader.readAsText(file);
  }

  // ------------------------------------------------------------------ 点击分派
  var ACTIONS = {
    'modal-close': function () { closeModal(); },
    'open-add-holding': function () { openHoldingModal(null, {}); },
    'holding-edit': function (btn) { openHoldingModal(btn.dataset.id, null); },
    'holding-delete': async function (btn) { await deleteHolding(btn.dataset.id); },
    'holding-save': async function (btn) { await withBusy(btn, saveHoldingFromModal); },
    'lookup-fund': async function (btn) { await withBusy(btn, lookupForModal); },
    'open-plan-modal': function () { openPlanModal(null, {}); },
    'plan-save': async function (btn) { await withBusy(btn, savePlanFromModal); },
    'plan-toggle': async function (btn) { await togglePlan(btn.dataset.id); },
    'plan-delete': async function (btn) { await deletePlan(btn.dataset.id); },
    'sell-confirm': async function (btn) { await withBusy(btn, function () { return confirmSell(btn.dataset.index); }); },
    'trade-undo': async function (btn) { await withBusy(btn, function () { return undoTrade(btn.dataset.id); }); },
    'quarter-done': async function () {
      var q = S.view && S.view.quarter;
      if (!q || !q.quarter) return;
      if (!window.confirm('标记 ' + q.quarter + ' 季度再平衡已完成？\n（只是提醒状态；后续请按参考调仓并修改持仓）')) return;
      await persist({ settings: Object.assign({}, S.state.settings, { quarter_done: q.quarter }) });
    },
    'quarter-reopen': async function () {
      await persist({ settings: Object.assign({}, S.state.settings, { quarter_done: '' }) });
    },
    'save-settings': async function (btn) { await withBusy(btn, saveSettings); },
    'sync': async function (btn) { await withBusy(btn, function () { return sync(false); }); },
    'force-nav': async function (btn) { await withBusy(btn, function () { return sync(true); }); },
    'toggle-recs': function () { UI.recAll = !UI.recAll; renderRecs(); },
    'rec-fill': function (btn) {
      var code = btn.dataset.code;
      var rec = (S.view.recommendations && S.view.recommendations.candidates) || [];
      var c = rec.find(function (x) { return x.code === code; });
      if (!c) return;
      if (c.fund) openHoldingModal(null, { kind: 'fund', code: c.fund.code, name: c.fund.name, bucket: 'ammo_index', index_code: c.code });
      else openHoldingModal(null, { bucket: 'ammo_index', index_code: c.code });
      toast('已填入参考基金，请补填持有份额（或当前市值）后保存；没有持仓可把份额填 0 先跟踪', 'info');
    },
    'new-plan-for-index': function (btn) {
      var code = btn.dataset.index;
      var hs = ((S.state && S.state.holdings) || []).filter(function (h) { return h.bucket === 'ammo_index' && h.index_code === code; });
      if (!hs.length) { toast('该指数还没有「弹药·已投指数」持仓，请先添加持仓', 'err'); return; }
      openPlanModal(hs[0].id, { index_code: code });
    }
  };

  function setupEvents() {
    document.addEventListener('click', function (e) {
      var btn = e.target.closest('[data-action]');
      if (!btn) return;
      var fn = ACTIONS[btn.dataset.action];
      if (!fn) return;
      try {
        var r = fn(btn);
        if (r && typeof r.catch === 'function') r.catch(function (err) { toast('操作失败：' + (err && err.message ? err.message : err), 'err'); });
      } catch (err) {
        toast('操作失败：' + (err && err.message ? err.message : err), 'err');
      }
    });

    document.addEventListener('change', function (e) {
      var t = e.target;
      if (!t) return;
      if (t.name === 'hf_kind') { updateHoldingModalFields(); return; }
      if (t.id === 'hf_bucket') { updateHoldingModalFields(); return; }
      if (t.id === 'pl_source') { updatePlanModalFields(); return; }
      if (t.id === 'fileImport') { importBackup(t.files && t.files[0]); t.value = ''; return; }
    });

    document.addEventListener('input', function (e) {
      var t = e.target;
      if (!t) return;
      if (t.closest && t.closest('#secSettings')) { UI.settingsDirty = true; }
    });

    $('#modal').addEventListener('click', function (e) {
      if (e.target === $('#modal')) closeModal();
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && !$('#modal').classList.contains('hidden')) closeModal();
    });

    $('#btnSync').addEventListener('click', function () { withBusy(this, function () { return sync(false); }); });
    $('#btnForceNav').addEventListener('click', function () { withBusy(this, function () { return sync(true); }); });
    $('#btnExport').addEventListener('click', function () { withBusy(this, exportBackup); });
    $('#btnImport').addEventListener('click', function () { $('#fileImport').click(); });
  }

  // ------------------------------------------------------------------ 渲染入口
  function render() {
    if (!S.view) return;
    renderHeader();
    renderBanner();
    renderOverview();
    renderSignals();
    renderPlans();
    renderHoldings();
    renderRecs();
    renderTrades();
    if (!UI.settingsDirty) renderSettings();
    renderFooter();
  }

  function renderFatal(message) {
    $('#hdrSub').textContent = '尚未连接';
    $('#banner').innerHTML = '<div class="alert warn"><b>无法连接本地模块</b><ul><li>' + esc(message) + '</li><li>请在仓库根目录运行：<code>.venv\\Scripts\\python.exe scripts\\portfolio_module.py</code>，然后刷新本页。</li></ul></div>';
    $('#main').innerHTML = '<section class="card"><div class="empty">本地模块没有响应。<br>确认服务已启动后刷新页面。</div></section>';
    $('#footer').textContent = '';
  }

  async function boot() {
    setupEvents();
    try {
      var j = await api('/api/sync', { method: 'POST', body: {} });
      applyResp(j);
      render();
      if (j.events && j.events.length) setTimeout(function () { toast(j.events[j.events.length - 1], 'ok'); }, 200);
    } catch (err) {
      try {
        var j2 = await api('/api/state');
        applyResp(j2);
        render();
      } catch (e2) {
        renderFatal(e2 && e2.message ? e2.message : (err && err.message ? err.message : String(err)));
        return;
      }
    }
    setInterval(function () { sync(false, { silent: true }); }, 5 * 60 * 1000);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
