(function () {
  'use strict';

  var S = { state: null, view: null, loading: true, lastSync: null };
  var UI = { valFilter: 'all', valQuery: '', valType: 'all', valShowAll: false,
    settingsDirty: false, tab: 'week', modal: null, quickEditId: null };
  var TABS = ['week', 'holdings', 'more'];
  var TAB_ALIAS = { overview: 'week', plans: 'more', recs: 'more' };

  var SIGNAL_CLASS = {
    buy: 'green', sell_pending: 'red', sell_paused: 'amber', sell_start: 'amber',
    wait_unit: 'amber', sell_done: 'gray', hold: 'gray', stale: 'amber', no_data: 'gray'
  };
  var PLAN_CLASS = {
    paused: 'gray', no_data: 'gray', none: 'gray', no_ammo: 'red', rounded_zero: 'gray',
    wait_unit: 'amber', pending_start: 'blue',
    pending_nav: 'blue', pending: 'blue', bought: 'green', undone: 'gray', other: 'gray',
    needs_setup: 'amber', not_due: 'gray', done_period: 'gray'
  };

  var $ = function (sel, root) { return (root || document).querySelector(sel); };

  function normalizeTab(tab) {
    if (TAB_ALIAS[tab]) return TAB_ALIAS[tab];
    return TABS.indexOf(tab) >= 0 ? tab : 'week';
  }

  function esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function bucketChildLabel(bucket) {
    var arr = (S.view && S.view.buckets) || [];
    for (var i = 0; i < arr.length; i++) {
      if (arr[i].bucket === bucket) return arr[i].child_label || arr[i].label || '';
    }
    return '';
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
  function daysSince(dateStr) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(dateStr || ''));
    if (!m) return null;
    var then = Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
    var now = new Date();
    var today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
    return Math.round((today - then) / 86400000);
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
  function head(title, hint, right) {
    return '<div class="card-head"><div class="ch-txt"><h2>' + title + '</h2>' + (hint ? '<p>' + hint + '</p>' : '') + '</div>'
      + (right ? '<div class="ch-act">' + right + '</div>' : '') + '</div>';
  }
  function bar(w, cls) {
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

  function applyTab(scroll) {
    UI.tab = normalizeTab(UI.tab);
    document.querySelectorAll('#tabs .tab').forEach(function (b) {
      var on = b.dataset.tab === UI.tab;
      b.classList.toggle('active', on);
      if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
    });
    document.querySelectorAll('#main > .pane').forEach(function (p) {
      p.classList.toggle('active', p.dataset.pane === UI.tab);
    });
    try { if (location.hash !== '#' + UI.tab) history.replaceState(null, '', '#' + UI.tab); } catch (e) { /* ignore */ }
    if (scroll) window.scrollTo(0, 0);
  }

  // ------------------------------------------------------------------ Header / Banner / Footer
  function renderHeader() {
    var v = S.view;
    if (!v) { $('#hdrSub').textContent = '尚未连接'; return; }
    var d = v.data || {};
    $('#hdrSub').textContent = '数据截至 ' + (d.asof || '—');
  }

  function renderBanner() {
    var v = S.view, el = $('#banner');
    if (!v) { el.innerHTML = ''; el.classList.add('hidden'); return; }
    // SQ40 只是估值参考（不再决定实际定投）。它的口径提示放到参考信号卡内，不再占顶部提示位。
    var ws = (v.warnings || []).filter(function (w) { return !/^SQ40(?:\s|$)/.test(String(w || '')); });
    if (!ws.length) { el.innerHTML = ''; el.classList.add('hidden'); return; }
    var li = function (w) { return '<li>' + esc(w) + '</li>'; };
    var rest = ws.slice(2);
    el.classList.remove('hidden');
    el.innerHTML = '<div class="alert"><span class="alert-ico">!</span><div class="alert-body"><b>'
      + (ws.length > 2 ? '有 ' + ws.length + ' 条提示' : '提示') + '</b><ul>' + ws.slice(0, 2).map(li).join('') + '</ul>'
      + (rest.length ? '<details class="fold"><summary>查看其余 ' + rest.length + ' 条提示</summary><ul>' + rest.map(li).join('') + '</ul></details>' : '')
      + '</div></div>';
  }

  function renderFooter() {
    var fd = (S.view && S.view.data) || {};
    $('#footer').textContent = '数据基准 ' + (fd.asof || '—') + ' · 最近同步 ' + (S.lastSync ? fmtTime(S.lastSync) : '—')
      + ' · 历史业绩不代表未来，不构成投资建议。';
  }

  // ------------------------------------------------------------------ 总览
  function allocRow(label, rule, amount, weight, devHtml) {
    return '<div class="alloc-row">'
      + '<div class="ar-label"><b>' + label + '</b><span>' + rule + '</span></div>'
      + '<div class="ar-bar">' + bar(weight, '') + '</div>'
      + '<div class="ar-val"><b>' + fmtPct(weight, 1) + '</b><span>¥' + fmtMoney(amount) + '</span></div>'
      + (devHtml != null ? '<div class="ar-dev">' + devHtml + '</div>' : '') + '</div>';
  }

  function topGroupGoal(g) {
    if (!g) return '';
    if (g.role === 'target') return '目标 ' + fmtPct(g.target_weight, 0);
    if (g.role === 'floor') return '底线 ' + fmtPct(g.target_weight, 0);
    if (g.role === 'mixed') return '底仓 + 灵活仓 · 不设目标';
    if (g.role === 'flex') return '主动 + 被动 · 不设目标';
    if (g.reference && g.target_weight != null) return '参考 ' + fmtPct(g.target_weight, 0) + ' · 不参与再平衡';
    return '不设目标';
  }

  function topGroupDev(g) {
    if (!g || g.deviation_pp == null) return '—';
    if (g.reference) return '较参考 ' + fmtSignedPp(g.deviation_pp, 1);
    var amt = Math.abs(Number(g.diff_amount || 0));
    if (g.role === 'floor') {
      return Number(g.diff_amount) >= 0 ? '高于底线 ¥' + fmtMoney(amt, 0) : '距底线还差 ¥' + fmtMoney(amt, 0);
    }
    return Number(g.diff_amount) >= 0 ? '超配 ¥' + fmtMoney(amt, 0) : '低配 ¥' + fmtMoney(amt, 0);
  }

  function renderOverview() {
    var v = S.view, a = v.allocation, q = v.quarter, rb = v.rebalance, st = S.state;
    var hs = st.holdings || [], total = a.total || 0;

    if (!hs.length) {
      $('#secOverview').innerHTML = '<div class="card start"><h2>还没有持仓</h2>'
        + '<p>输入基金代码，系统会自动识别分类和跟踪指数。指数基金保存时会同时创建定投计划。</p>'
        + '<div class="quick-actions"><button type="button" class="btn primary" data-action="switch-tab" data-tab="holdings">＋ 添加持仓</button></div></div>';
      return;
    }

    var html = '<div class="hero card"><div class="hero-main"><div class="eyebrow">总资产</div>'
      + '<div class="hero-num">¥' + fmtMoney(total) + '</div>'
      + '<div class="hero-meta">' + hs.length + ' 条持仓' + ((a.missing || []).length ? ' · ' + a.missing.length + ' 条缺净值' : '') + '</div></div>'
      + '<div class="hero-split">';
    (a.groups || []).forEach(function (g) {
      html += '<a class="split group-card" href="#group-' + esc(g.group) + '">'
        + '<span class="split-k">' + esc(g.label) + '</span>'
        + '<span class="split-goal">' + esc(topGroupGoal(g)) + '</span>'
        + '<div class="split-v">' + fmtPct(g.weight, 1) + '</div>'
        + '<div class="split-a">¥' + fmtMoney(g.amount, 0) + '</div>'
        + '<div class="split-dev">' + esc(topGroupDev(g)) + '</div></a>';
    });
    html += '</div></div>';
    html += '<details class="help"><summary>口径说明</summary><p>三顶桶：红利目标 30%（红利低波100 20% + 自由现金流 5% + 国证价值100 5%）；债券不设顶层目标，分底仓（只补不卖，参考底线 10%）与灵活仓（弹药·债券基金）；指数不设目标，分主动（弹药·主动权益）与被动（弹药·已投指数）。弹药合计参考 60%、不参与再平衡。红利三部分按目标做季度再平衡；资金不够时先补低配部分，债券底仓只补不卖，灵活仓与指数桶只作为弹药不参与再平衡。按桶归类，未穿透基金持仓：固收+ 基金归在债桶时，其股票敞口不计入权益。自动记账只写本页模拟持仓，不会向基金公司下单；实际成交后请核对持仓。</p></details>';
    if (!(v.unit && v.unit.unit > 0)) {
      if (sq40Mode()) {
        html += '<div class="notice-inline"><span>SQ40 的 A0 每季度按当时总资产锁定一次；本季尚未锁定且当前总资产为 0 或持仓缺少净值，每份金额暂时算不出。请检查持仓。</span>'
          + '<button type="button" class="btn small primary" data-action="goto-holdings">检查持仓</button></div>';
      } else if (v.unit && v.unit.a0_mode === 'auto') {
        html += '<div class="notice-inline"><span>总资产为 0 或缺净值，每份金额暂时算不出。</span>'
          + '<button type="button" class="btn small primary" data-action="goto-holdings">检查持仓</button></div>';
      } else {
        html += '<div class="notice-inline"><span>还没设置每份基数 U，本周金额算不出。</span>'
          + '<button type="button" class="btn small primary" data-action="goto-a0">去设置 A0</button></div>';
      }
    }

    var done = st.settings.quarter_done === q.quarter;
    if (q.due && total > 0) {
      var needTotal = Number(rb.buys_total || 0) + Number(rb.unfunded_total || 0);
      html += '<div class="card rb-card"><div class="rb-head"><div><div class="rb-title"><h3>季度再平衡</h3>'
        + '<span class="badge ' + (done ? 'green' : 'amber') + '">' + esc(q.window || q.quarter) + (done ? ' · 已关闭提醒' : '') + '</span></div>';
      if (!(rb.rows && rb.rows.length)) {
        html += '<p class="inline-empty">固定仓偏离均在 ¥1 内，本季无需调整。</p>';
      } else {
        var parts = [];
        if (needTotal > 0) parts.push('需补 <b>¥' + fmtMoney(needTotal, 0) + '</b>');
        if (rb.cash_available > 0) parts.push('可用弹药 <b>¥' + fmtMoney(rb.cash_available, 0) + '</b>');
        if (rb.sells_total > 0) parts.push('卖出回款 <b>¥' + fmtMoney(rb.sells_total, 0) + '</b>');
        if (rb.unfunded_total > 0) parts.push('未覆盖 <b>¥' + fmtMoney(rb.unfunded_total, 0) + '</b>');
        html += '<p class="rb-lead">' + parts.join(' · ') + '</p>';
      }
      html += '</div><div class="rb-act">';
      if (done) html += '<button type="button" class="btn ghost small" data-action="quarter-reopen">恢复提醒</button>';
      else html += '<button type="button" class="btn ghost small" data-action="quarter-done">本季不再提醒</button>';
      html += '</div></div>';
      if (rb.rows && rb.rows.length) {
        html += '<div class="rb-gaps">';
        rb.rows.forEach(function (r) {
          var bits = [];
          if (r.amount > 0) bits.push('操作 ¥' + fmtMoney(r.amount, 0));
          if (r.unfilled > 0) bits.push('缺 ¥' + fmtMoney(r.unfilled, 0));
          html += '<div class="rb-gap"><span>' + (r.side === 'sell' ? '<span class="badge red">卖</span> ' : '') + esc(r.label) + '</span><b>' + bits.join(' · ') + '</b></div>';
        });
        html += '</div>';
        html += '<details class="help"><summary>再平衡说明</summary><p>只提示参考，不自动调仓。只对红利三部分（20% / 5% / 5%）做季度再平衡：优先用弹药·债券基金（灵活仓）补低配，卖出回款也优先补缺口；债券底仓只补不卖。债券桶与指数桶不设顶层目标；灵活仓和指数桶里的主动/被动都是弹药，不参与再平衡。</p></details>';
      }
      html += '</div>';
    }
    $('#secOverview').innerHTML = html;
  }

  // ------------------------------------------------------------------ 本周：实际定投状态
  // 本周页先回答「我的定投现在怎样、还缺哪一步」，SQ40 参考信号放在下面只作估值参考。
  function weekPlanNeedsSetup(p) {
    return !!(p && p.active && p.exec_mode !== 'legacy' && !p.custom_configured);
  }

  function weekPlanBadge(p) {
    if (weekPlanNeedsSetup(p)) return { label: '待设置', cls: 'amber' };
    switch (p.week_status) {
      case 'bought': return { label: '已自动买入', cls: 'green' };
      case 'pending_nav': return { label: '待净值确认', cls: 'blue' };
      case 'pending': return { label: '待记账', cls: 'blue' };
      case 'no_ammo': return { label: '弹药不足', cls: 'red' };
      case 'rounded_zero': return { label: '金额为 0', cls: 'gray' };
      case 'undone': return { label: '已撤销', cls: 'gray' };
      case 'other': return { label: '已处理', cls: 'gray' };
      case 'pending_start': return { label: '尚未到首个定投日', cls: 'blue' };
      case 'done_period': return { label: '本期已投', cls: 'gray' };
      case 'not_due': return { label: '未到定投日', cls: 'gray' };
      default: return { label: p.week_label || '—', cls: PLAN_CLASS[p.week_status] || 'gray' };
    }
  }

  function weekPlanActualAmount(p) {
    if (p.processed && p.processed.amount != null) return Number(p.processed.amount);
    return Number(p.custom_amount || 0);
  }

  function renderWeekPlans() {
    var el = $('#secWeekPlans');
    if (!el) return;
    var v = S.view, plans = v.plans || [];
    var html = '<div class="card week-plans">' + head('本周定投', '按每只计划自己设置的周期和金额自动记账；只写本页模拟持仓，不会向基金公司下单。',
      '<button type="button" class="btn small ghost" data-action="goto-plans">全部计划 →</button>');
    var active = plans.filter(function (p) { return p.active; });
    if (!active.length) {
      html += '<div class="empty">' + (plans.length ? '当前没有进行中的定投计划。' : '还没有定投计划。添加指数基金时会自动创建。')
        + '<button type="button" class="btn small primary" data-action="goto-plans">' + (plans.length ? '管理定投计划' : '去定投计划') + '</button></div>'
        + '<details class="help"><summary>说明</summary><p>新计划先填周期和每期金额，保存后从下一个定投日开始自动记账，当天不追溯。</p></details></div>';
      el.innerHTML = html;
      return;
    }
    var custom = active.filter(function (p) { return p.exec_mode !== 'legacy'; });
    var legacy = active.filter(function (p) { return p.exec_mode === 'legacy'; });
    var setup = custom.filter(weekPlanNeedsSetup);
    var configured = custom.filter(function (p) { return p.custom_configured; });
    var focusStatus = ['bought', 'pending_nav', 'pending', 'no_ammo', 'rounded_zero', 'undone', 'other', 'pending_start'];
    var visible = configured.filter(function (p) { return focusStatus.indexOf(p.week_status) >= 0; });
    var quiet = configured.filter(function (p) { return visible.indexOf(p) < 0; });
    var bought = configured.filter(function (p) { return p.week_status === 'bought'; });
    var pending = configured.filter(function (p) { return p.week_status === 'pending_nav' || p.week_status === 'pending'; });
    var boughtTotal = bought.reduce(function (sum, p) { return sum + weekPlanActualAmount(p); }, 0);

    if (setup.length) {
      html += '<div class="wp-setup"><div><b>' + setup.length + ' 只计划还没设置周期和金额</b>'
        + '<span>设置并保存后，从下一个定投日开始自动记账；这一步完成前不会自动买入。</span></div>'
        + '<button type="button" class="btn small primary" data-action="open-batch-plan-setup">统一设置（' + setup.length + ' 只）</button></div>';
    }
    html += '<div class="wp-sum">'
      + '<div class="wp-stat"><span>本周已自动买入</span><b>¥' + fmtMoney(boughtTotal, 2) + '</b><em>' + bought.length + ' 笔</em></div>'
      + '<div class="wp-stat"><span>待净值确认</span><b>' + pending.length + ' 笔</b><em>' + (pending.length ? '净值公布后自动记账' : '暂无') + '</em></div>'
      + (setup.length ? '<div class="wp-stat warn"><span>待设置</span><b>' + setup.length + ' 只</b><em>设置前不会自动投</em></div>' : '')
      + '</div>';

    setup.forEach(function (p) {
      html += '<div class="do-item wp-item"><div class="do-info"><div class="do-title"><b>' + esc(p.fund_name) + '</b> '
        + '<span class="badge amber">待设置</span></div>'
        + '<div class="do-meta">' + esc(p.fund_code || '') + ' → ' + esc(p.index_name || '') + ' · 还没填周期和每期金额</div></div>'
        + '<div class="do-side"><div class="do-btn"><button type="button" class="btn small primary" data-action="plan-edit" data-id="' + esc(p.id) + '">去设置</button></div></div></div>';
    });
    visible.forEach(function (p) {
      var badge = weekPlanBadge(p);
      var amt = weekPlanActualAmount(p);
      var freq = scheduleLabelOf(p);
      var sub = freq;
      var mainAmt = '¥' + fmtMoney(amt, 2);
      if (p.week_status === 'bought') {
        sub = freq + ((p.processed && p.processed.partial) ? ' · 按可用弹药部分买入' : ' · 已记入模拟持仓');
      } else if (p.week_status === 'pending_nav' || p.week_status === 'pending') {
        sub = freq + ' · 等净值公布后记账';
      } else if (p.week_status === 'pending_start') {
        sub = freq + (p.next_due ? ' · 下一期 ' + p.next_due : '');
      } else if (p.week_status === 'no_ammo') {
        sub = freq + ' · 本期未买入';
      } else if (p.week_status === 'undone') {
        sub = freq + ' · 本期交易已撤销';
      } else if (p.week_status === 'rounded_zero') {
        sub = freq + ' · 金额未计入';
      }
      html += '<div class="do-item wp-item"><div class="do-info"><div class="do-title"><b>' + esc(p.fund_name) + '</b> '
        + '<span class="badge ' + badge.cls + '">' + esc(badge.label) + '</span></div>'
        + '<div class="do-meta">' + esc(p.fund_code || '') + ' → ' + esc(p.index_name || '') + ' · ' + esc(sub) + '</div></div>'
        + '<div class="do-side"><div class="do-amt"><b>' + mainAmt + '</b><span>' + esc(freq) + '</span></div></div></div>';
    });
    if (!setup.length && !visible.length) {
      html += '<div class="allclear"><b>本周定投没有待办</b><span>其余 ' + quiet.length + ' 只未到定投日或本期已投，系统会按计划继续检查。</span></div>';
    }
    if (quiet.length) {
      html += '<details class="fold-list"><summary>查看其余 ' + quiet.length + ' 只（未到定投日 / 本期已投）</summary>';
      quiet.forEach(function (p) {
        html += '<div class="do-rest"><span><b>' + esc(p.fund_name) + '</b> <span class="badge ' + (PLAN_CLASS[p.week_status] || 'gray') + '">'
          + esc(p.week_label || '—') + '</span></span><span class="muted">' + esc(scheduleLabelOf(p)) + ' · 每期 ¥'
          + fmtMoney(p.custom_amount, 2) + '</span></div>';
      });
      html += '</details>';
    }
    if (legacy.length) {
      html += '<div class="pending-note"><span>旧版计划</span><b>' + legacy.length + ' 只</b>'
        + '<span class="muted">仍按旧规则展示；可在「计划与设置」点修改，改为自定义周期与金额</span>'
        + '<button type="button" class="linkbtn" data-action="switch-tab" data-tab="more">查看计划</button></div>';
    }
    html += '<details class="help"><summary>说明</summary><p>这里只看实际定投计划：每只按你设置的周期（每日 / 每周选周几 / 每月选几号）、每期金额和资金来源自动记账。未设置不会自动投；设置或修改后从今天之后的第一个定投日生效，当天不追溯。主动权益基金也可设固定金额定投。下方「参考信号」只展示指数分位和参考金额，不决定实际扣款。</p></details></div>';
    el.innerHTML = html;
  }

  // ------------------------------------------------------------------ 本周：仓位一览
  function renderWeekHoldings() {
    var el = $('#secWeekHoldings');
    if (!el) return;
    var v = S.view, a = v.allocation, hs = a.holdings || [];
    if (!hs.length) { el.innerHTML = ''; return; }
    function subRule(r) {
      if (r.bucket === 'ammo_cash') return '债券中的灵活仓 · 不设目标';
      if (r.bucket === 'ammo_active') return '指数中的主动仓位 · 不设目标';
      if (r.bucket === 'ammo_index') return '指数中的被动仓位 · 不设目标';
      if (r.role === 'flex') return '不设目标';
      if (r.role === 'floor') return '底线 ' + fmtPct(r.target_weight, 0) + ' · 只补不卖';
      if (r.target_weight != null) return '目标 ' + fmtPct(r.target_weight, 0);
      return '';
    }
    function subDev(r) {
      if (r.role === 'flex' || r.deviation_pp == null) return '—';
      var amt = Math.abs(Number(r.diff_amount || 0));
      if (r.role === 'floor') {
        return Number(r.diff_amount) >= 0 ? '高于底线 ¥' + fmtMoney(amt, 0) : '距底线还差 ¥' + fmtMoney(amt, 0);
      }
      return Number(r.diff_amount) >= 0 ? '超配 ¥' + fmtMoney(amt, 0) : '低配 ¥' + fmtMoney(amt, 0);
    }
    var html = '<div class="card">' + head('仓位一览', '三顶桶 → 桶内二级分类', '<button type="button" class="btn small ghost" data-action="switch-tab" data-tab="holdings">' + hs.length + ' 只基金 →</button>')
      + '<div class="alloc-grid">';
    (a.groups || []).forEach(function (g) {
      html += '<div class="alloc-group" id="group-' + esc(g.group) + '">'
        + '<div class="alloc-head"><div><h3>' + esc(g.label) + '</h3>'
        + '<div class="ah-note">' + esc(topGroupGoal(g)) + ' · ' + esc(g.count) + ' 条持仓</div></div>'
        + '<div class="ah-val"><b>' + fmtPct(g.weight, 1) + '</b><span>¥' + fmtMoney(g.amount, 0) + '</span></div></div>'
        + '<div class="group-dev">' + esc(topGroupDev(g)) + '</div>';
      (g.children || []).forEach(function (r) {
        html += '<div class="alloc-row">'
          + '<div class="ar-label"><b>' + esc(r.label) + '</b><span>' + esc(subRule(r)) + '</span></div>'
          + '<div class="ar-bar">' + bar(r.weight, '') + '</div>'
          + '<div class="ar-val"><b>' + fmtPct(r.weight, 1) + '</b><span>¥' + fmtMoney(r.amount, 0) + '</span></div>'
          + '<div class="ar-dev">' + esc(subDev(r)) + '</div></div>';
      });
      html += '</div>';
    });
    el.innerHTML = html + '</div></div>';
  }

  // ------------------------------------------------------------------ 本周操作
  function sq40Mode() {
    return !!(S.view && S.view.unit && S.view.unit.dca_mode === 'sq40');
  }

  function sq40PreviewText(a0) {
    var u = (S.view && S.view.unit) || {};
    var meta = u.sq40 || {};
    if (!(Number(a0) > 0) || meta.n == null) return 'SQ40 的 A0 每季度按当时总资产锁定一次；本季尚未锁定且当前总资产为 0 或持仓缺少净值，暂未算出每份金额，补齐后自动计算。';
    var n = Number(meta.n), base = Number(a0) * 0.004 / Math.sqrt(n), wk = base * 12 / 52;
    var tiers = [5, 3, 2, 1].map(function (k) { return k + ' 份 ¥' + (Math.round(wk * k / 10) * 10); }).join(' · ');
    var locked = meta.locked ? '本月已锁定' : '本月未锁定（按当前参与只数预览）';
    var a0State = u.a0_locked
      ? (u.a0_quarter || '本季') + ' 已季度锁定，季内不变'
      : (u.a0_quarter || '本季') + ' 未锁定，按当前总资产预览，首个处理周锁定';
    return 'A0 = ¥' + fmtMoney(a0, 0) + '（' + a0State + '）· N=' + n + '（参与 ' + (meta.n_raw != null ? meta.n_raw : n) + ' 只，' + locked + '）· 每只每月 1 份基数 ¥'
      + base.toFixed(2) + ' · 周每份 U ¥' + wk.toFixed(2) + ' · 当周到档（10 元取整）：' + tiers + '。';
  }

  function signalShortText(s) {
    switch (s.status) {
      case 'buy': return '本周买 ' + s.k + ' 份 · ¥' + fmtMoney(s.amount, 0) + (s.has_plan ? '' : '（未设计划）');
      case 'wait_unit': return '本周参考买 ' + s.k + ' 份 · ' + (sq40Mode() ? '待算每份基数' : '待设每份基数');
      case 'sell_pending': return '第 ' + s.week_no + '/6 周 · 卖 ¥' + fmtMoney(s.slice);
      case 'sell_paused': return '卖出暂停，剩余 ' + s.left + ' 次';
      case 'sell_start': return '将生成 6 周卖出计划';
      case 'sell_done': return '6 周卖出已完成';
      case 'hold': return '不买不卖';
      case 'stale': return '估值过期，不出信号';
      default: return '暂无信号';
    }
  }

  function renderSignals() {
    var v = S.view, sigs = v.signals || [];
    var plansByIndex = {};
    (v.plans || []).forEach(function (p) {
      if (p.active && p.index_code && p.holding_bucket === 'ammo_index' && !plansByIndex[p.index_code]) plansByIndex[p.index_code] = p;
    });
    var html = '<div class="card week-actions">' + head(sq40Mode() ? 'SQ40 参考信号' : '参考信号',
      '低估买入金额按档位计算，只作估值参考、不决定实际定投；实际记账仍按每只计划的周期和金额。', '');
    if (!sigs.length) {
      html += '<div class="empty">还没有绑定指数的持仓。添加指数基金后会自动出现在这里。'
        + '<button type="button" class="btn small ghost" data-action="open-add-holding">＋ 添加持仓</button></div></div>';
      $('#secSignals').innerHTML = html;
      return;
    }
    var actionStatus = { buy: true, wait_unit: true, sell_pending: true, sell_start: true, sell_paused: true };
    var actions = sigs.filter(function (s) { return actionStatus[s.status]; });
    var rest = sigs.filter(function (s) { return !actionStatus[s.status]; });
    var buySigs = actions.filter(function (s) { return s.status === 'buy' || s.status === 'wait_unit'; });
    if (buySigs.length) {
      var buySum = 0, anyWait = false;
      buySigs.forEach(function (s) {
        if (s.status === 'wait_unit') anyWait = true;
        else buySum += Number(s.amount || 0);
      });
      html += '<div class="act-total"><span class="act-k">本周推荐买入</span>';
      if (anyWait && !(buySum > 0)) html += '<b>' + (sq40Mode() ? '待算每份基数' : '待设每份基数') + '</b>';
      else html += '<b>¥' + fmtMoney(buySum, 0) + '</b>' + (anyWait ? '<span class="muted">（部分' + (sq40Mode() ? '待算每份基数' : '待设 U') + '）</span>' : '');
      html += '<span class="act-n">' + buySigs.length + ' 只指数</span></div>';
    }

    function actionRow(s) {
      var cls = SIGNAL_CLASS[s.status] || 'gray';
      var btn = '';
      if (s.status === 'sell_pending') {
        btn = '<button type="button" class="btn small danger" data-action="sell-confirm" data-index="' + esc(s.index_code) + '">记录已卖</button>';
      } else if (s.status === 'wait_unit') {
        btn = sq40Mode()
          ? '<button type="button" class="btn small primary" data-action="goto-holdings">检查持仓</button>'
          : (S.view.unit && S.view.unit.a0_mode === 'auto'
          ? '<button type="button" class="btn small primary" data-action="goto-holdings">检查持仓</button>'
          : '<button type="button" class="btn small primary" data-action="goto-a0">去设 A0</button>');
      } else if (s.status === 'buy') {
        var ap = plansByIndex[s.index_code];
        if (!ap) {
          btn = '<button type="button" class="btn small primary" data-action="new-plan-for-index" data-index="' + esc(s.index_code) + '">设计划</button>';
        } else if (ap.exec_mode !== 'legacy' && !ap.custom_configured) {
          btn = '<button type="button" class="btn small primary" data-action="plan-edit" data-id="' + esc(ap.id) + '">去设置</button>';
        } else {
          btn = '<button type="button" class="btn small ghost" data-action="plan-edit" data-id="' + esc(ap.id) + '">改计划</button>';
        }
      }
      var pTxt = s.comp_pct != null ? Number(s.comp_pct).toFixed(1) : '—';
      var amtMain = '—', amtSub = '';
      if (s.status === 'buy') { amtMain = '¥' + fmtMoney(s.amount, 0); amtSub = s.k + ' 份'; }
      else if (s.status === 'wait_unit') { amtMain = sq40Mode() ? '待算每份基数' : '待设 U'; amtSub = s.k + ' 份'; }
      else if (s.status === 'sell_pending') { amtMain = '¥' + fmtMoney(s.slice, 0); amtSub = '第 ' + s.week_no + '/6 周'; }
      else if (s.status === 'sell_start') { amtMain = '卖出'; amtSub = '待开始'; }
      else if (s.status === 'sell_paused') { amtMain = '暂停'; amtSub = '剩 ' + s.left + ' 周'; }
      else if (s.status === 'sell_done') { amtMain = '完成'; amtSub = '6 周'; }
      return '<div class="do-item"><div class="do-info"><div class="do-title"><b>' + esc(s.index_name) + '</b> '
        + '<span class="badge ' + cls + '">' + esc(s.status_label) + '</span></div>'
        + '<div class="do-meta">p ' + pTxt + ' · 持仓 ¥' + fmtMoney(s.group_value, 0) + '</div></div>'
        + '<div class="do-side"><div class="do-amt"><b>' + amtMain + '</b><span>' + amtSub + '</span></div>'
        + (btn ? '<div class="do-btn">' + btn + '</div>' : '') + '</div></div>';
    }

    if (actions.length) {
      actions.forEach(function (s) { html += actionRow(s); });
    } else {
      html += '<div class="allclear"><b>本周不用动</b><span>没有指数到低估买入档，也没有高估卖出。</span></div>';
    }
    if (rest.length) {
      html += '<details class="fold-list"><summary>查看其余 ' + rest.length + ' 只指数</summary>';
      rest.forEach(function (s) {
        var cls = SIGNAL_CLASS[s.status] || 'gray';
        html += '<div class="do-rest"><span><b>' + esc(s.index_name) + '</b> <span class="badge ' + cls + '">' + esc(s.status_label) + '</span></span>'
          + '<span class="muted">p ' + (s.comp_pct != null ? Number(s.comp_pct).toFixed(1) : '—') + ' · 持仓 ¥' + fmtMoney(s.group_value, 0) + '</span></div>';
      });
      html += '</details>';
    }
    var refWarnings = (v.warnings || []).filter(function (w) { return /^SQ40(?:\s|$)/.test(String(w || '')); });
    html += '<details class="help"><summary>说明</summary><p>只列需要动作的指数；其余折叠。自动记账只写本页模拟持仓，不会向基金公司下单。新计划保存后从下一个定投日生效（当天不追溯）。</p>'
      + (refWarnings.length ? '<p class="warn-txt">参考计算提示：' + refWarnings.map(esc).join('；') + '</p>' : '')
      + '</details>';
    html += '</div>';
    $('#secSignals').innerHTML = html;
  }

  // ------------------------------------------------------------------ 定投计划
  function recommendedPlanCandidates() {
    var plans = (S.view && S.view.plans) || [];
    var holdings = (S.state && S.state.holdings) || [];
    var out = [];
    (S.view.signals || []).forEach(function (s) {
      if (s.status !== 'buy' || !(Number(s.amount) > 0)) return;
      var active = null;
      plans.forEach(function (p) {
        if (p.active && p.index_code === s.index_code && !active) active = p;
      });
      if (active && active.exec_mode !== 'legacy' && active.custom_configured) return;
      var h = active
        ? holdings.find(function (x) { return x.id === active.holding_id; })
        : holdings.find(function (x) { return x.bucket === 'ammo_index' && x.index_code === s.index_code; });
      if (!h || h.bucket !== 'ammo_index') return;
      out.push({
        code: s.index_code, index_name: s.index_name, holding_id: h.id,
        fund_name: h.name, fund_code: h.code,
        amount: Math.round(Number(s.amount) * 100) / 100,
        k: s.k, p: s.comp_pct, plan_id: active ? active.id : null,
      });
    });
    return out;
  }

  function renderPlans() {
    var v = S.view, u = v.unit, plans = v.plans || [];
    var setupCount = plans.filter(function (p) { return p.active && p.exec_mode !== 'legacy' && !p.custom_configured; }).length;
    var recCount = recommendedPlanCandidates().length;
    var html = '<div class="card">' + head('定投计划', '',
      (recCount ? '<button type="button" class="btn small primary" data-action="open-recommended-plan-setup">按推荐一键设置（' + recCount + ' 只）</button> ' : '')
      + (setupCount ? '<button type="button" class="btn small' + (recCount ? ' ghost' : ' primary') + '" data-action="open-batch-plan-setup">统一设置（' + setupCount + ' 只）</button> ' : '')
      + '<button type="button" class="btn small' + (setupCount ? ' ghost' : ' primary') + '" data-action="open-plan-modal">＋ 新建</button>');
    html += '<div class="plan-brief"><span class="u-badge">' + (u.dca_mode === 'sq40' ? 'SQ40 仅参考' : '每份 U 仅参考') + '</span>'
      + '<span class="rule-txt">实际扣款只看每只计划的周期与金额；还没设置的，点「统一设置」或逐只「设置」。</span></div>';
    var ruleHtml = '';
    if (u.dca_mode === 'sq40') {
      var sqm = u.sq40 || {};
      ruleHtml += '<div class="rule-line"><span class="u-badge">SQ40 · 每只每份 U ' + (u.unit > 0 ? '¥' + fmtMoney(u.unit_display) : '—') + '</span>'
        + '<span class="rule-txt">参与 ' + (sqm.n_raw != null ? sqm.n_raw : '—') + ' 只（N=' + (sqm.n != null ? sqm.n : '—') + '，每月首周锁定）'
        + ' · 每只每月 1 份基数 ' + (u.unit > 0 ? '¥' + fmtMoney(sqm.base_monthly || 0) : '待算每份基数') + '（0.4%×A0÷√N；A0 每季首个处理周按当时总资产锁定，季内用该锁定值' + (u.a0_locked ? '' : '，当前为预览') + '）'
        + ' · ≤5 买 5 份 · ≤10 买 3 份 · ≤15 买 2 份 · ≤20 买 1 份；首次 ≥80 分 6 周卖完。</span></div>';
    } else {
      ruleHtml += '<div class="rule-line"><span class="u-badge">每份 U ' + (u.unit > 0 ? '¥' + fmtMoney(u.unit_display) : '—') + '</span>'
        + '<span class="rule-txt">≤5 买 5 份 · ≤10 买 3 份 · ≤15 买 2 份 · ≤20 买 1 份；首次 ≥80 分 6 周卖完。</span></div>';
    }
    ruleHtml += '<div class="rule-line"><span class="u-badge">自定义定投</span>'
      + '<span class="rule-txt">实际买入按每只计划自己设置的周期和每期金额自动记账（用信号日之后第一条净值）；上方档位、基数与表内「参考」金额只展示，不再作为自动买入依据。旧计划请点「修改」设置周期与金额。</span></div>';
    html += '<details class="help"><summary>规则与参考档位</summary>' + ruleHtml + '</details>';
    if (!plans.length) {
      html += '<div class="empty">还没有定投计划。添加指数基金时会自动创建；也可手动新建。</div>'
        + '<details class="help"><summary>说明</summary><p>自定义计划按周期（每日 / 每周选周几 / 每月选几号）和固定金额自动检查；保存后从下一个定投日生效，当天不追溯。主动权益基金也能设定投（按固定金额，不看估值）。自动记账只写本页模拟持仓。</p></details></div>';
      $('#secPlans').innerHTML = html;
      return;
    }

    html += '<div class="table-wrap"><table><thead><tr><th>基金 / 指数</th><th class="num">分位</th><th>本周</th><th>状态</th><th></th></tr></thead><tbody>';
    plans.forEach(function (p) {
      var isCustom = p.exec_mode !== 'legacy';
      var needsSetup = isCustom && !p.custom_configured && p.active;
      var cls = needsSetup ? 'amber' : (PLAN_CLASS[p.week_status] || 'gray');
      var statusLabel = needsSetup ? '待设置' : (p.week_label || '—');
      var src = '外部结余';
      if (p.source === 'ammo') {
        var ah = ((S.state && S.state.holdings) || []).find(function (h) { return h.id === p.ammo_holding_id; });
        src = ah ? '弹药·' + esc(ah.name) : '弹药·债券基金';
      }
      var amountCell = '—';
      if (!isCustom) {
        if (p.week_status === 'pending_start') {
          amountCell = '<span class="muted">—</span>';
        } else if (p.active && p.fresh && p.k > 0) {
          if (Number(p.amount || 0) > 0) {
            amountCell = '<b>' + p.k + ' 份 · ¥' + fmtMoney(p.amount, 0) + '</b>';
          } else {
            amountCell = '<b>' + p.k + ' 份</b><div class="cell-sub">' + (p.week_status === 'rounded_zero' ? '圆整为 0' : '金额未算') + '</div>';
          }
        } else if (p.active && p.fresh && p.k === 0) {
          amountCell = '<span class="muted">0 份</span>';
        }
      } else {
        var refTxt = '—';
        if (p.fresh) refTxt = p.k > 0 ? (p.k + ' 份 · ¥' + fmtMoney(p.amount, 0)) : '0 份';
        var actual = (p.processed && p.processed.amount != null) ? Number(p.processed.amount) : Number(p.custom_amount || 0);
        var showActual = p.active && p.custom_configured
          && (p.due || ['bought', 'undone', 'no_ammo', 'pending', 'pending_nav', 'other'].indexOf(p.week_status) >= 0);
        if (showActual && actual > 0) {
          amountCell = '<b>¥' + fmtMoney(actual, 2) + '</b><div class="cell-sub">' + esc(p.custom_schedule_label || p.custom_freq_label || '自定义')
            + (p.processed && p.processed.partial ? ' · 按可用弹药部分买入' : '') + '</div>';
        } else if (p.active && p.custom_configured) {
          amountCell = '<span class="muted">—</span><div class="cell-sub">' + esc(p.custom_schedule_label || p.custom_freq_label || '自定义') + '</div>';
        } else {
          amountCell = '<span class="muted">—</span><div class="cell-sub">自定义计划未设置</div>';
        }
        amountCell += '<div class="cell-sub">参考：' + refTxt + '</div>';
      }
      html += '<tr' + (p.active ? '' : ' class="row-dim"') + '>'
        + '<td><div class="cell-main">' + esc(p.fund_name) + '</div><div class="cell-sub"><span class="code">' + esc(p.fund_code) + '</span> → ' + esc(p.index_name) + ' · ' + src + '</div></td>'
        + '<td class="num nowrap">' + (p.p != null ? '<b>' + Number(p.p).toFixed(1) + '</b>' : '—') + '</td>'
        + '<td class="nowrap">' + amountCell + '</td>'
        + '<td><span class="badge ' + cls + '" title="' + esc(p.message || '') + '">' + esc(statusLabel) + '</span></td>'
        + '<td class="nowrap right"><button type="button" class="btn small ghost" data-action="plan-edit" data-id="' + esc(p.id) + '">' + (needsSetup ? '设置' : '修改') + '</button> '
        + '<button type="button" class="btn small ghost" data-action="plan-toggle" data-id="' + esc(p.id) + '">' + (p.active ? '暂停' : '启用') + '</button> '
        + '<button type="button" class="btn small danger" data-action="plan-delete" data-id="' + esc(p.id) + '">删除</button></td></tr>';
    });
    html += '</tbody></table></div>'
      + '<details class="help"><summary>说明</summary><p>自定义计划按你设置的周期（每日 / 每周选周几 / 每月选几号）和每期金额自动检查；保存后从下一个定投日生效，当天不追溯。估值分位、档位、基数和参考金额只展示与提醒，不决定实际买入金额。主动权益基金没有估值信号，也可按固定金额定投。自动记账只写本页模拟持仓。</p></details></div>';
    $('#secPlans').innerHTML = html;
  }

  // ------------------------------------------------------------------ 我的持仓
  function renderHoldings() {
    var v = S.view, a = v.allocation, hs = a.holdings || [];
    var uniMap = {};
    (v.universe || []).forEach(function (u) { uniMap[u.code] = u; });
    var unbound = ((S.state && S.state.holdings) || []).filter(function (h) {
      return h.kind !== 'cash' && h.bucket === 'ammo_index' && !h.index_code;
    }).length;
    var right = '';
    if (unbound) right += '<button type="button" class="btn small ghost" data-action="identify-unbound">识别未绑定（' + unbound + '）</button> ';
    right += '<button type="button" class="btn small primary" data-action="open-add-holding">＋ 添加持仓</button>';
    var html = '<div class="card">' + head('持仓', '点「改份额」可直接更新', right);
    if (!hs.length) {
      html += '<div class="empty">还没有持仓。输入基金代码后会自动识别分类和跟踪指数。</div></div>';
      $('#secHoldings').innerHTML = html;
      return;
    }
    function holdingHtml(h) {
      var isCash = h.kind === 'cash';
      var idx = h.index_code ? uniMap[h.index_code] : null;
      var idxTxt = '';
      if (h.bucket === 'ammo_index') {
        idxTxt = h.index_code
          ? ' · 跟踪 ' + (idx ? esc(idx.name) : esc(h.index_code))
          : ' · <span class="warn-txt">未绑定指数</span>';
      }
      var navAge = daysSince(h.nav_date);
      var fundLine = isCash ? '手工金额' : '<span class="code">' + esc(h.code) + '</span> · ' + fmtShares(h.shares) + ' 份'
        + (h.nav != null ? ' · 净值 ' + fmtNav(h.nav) + (h.nav_date ? '（' + esc(h.nav_date) + '）' : '') : '');
      if (!isCash && h.nav != null && navAge != null && navAge > 10) {
        fundLine += ' <span class="badge amber">净值较旧 ' + navAge + ' 天</span>';
      }
      var valueHtml = h.value == null ? '<span class="badge amber">缺净值</span>' : '<b>¥' + fmtMoney(h.value) + '</b>';
      var weightHtml = h.weight == null ? '' : '<span>' + fmtPct(h.weight, 1) + '</span>';
      var editing = UI.quickEditId === h.id;
      var activePlan = ((v.plans || []).find(function (p) {
        return p.active && p.holding_id === h.id;
      }) || null);
      var showPlanBtn = !isCash && (h.bucket === 'ammo_active' || (h.bucket === 'ammo_index' && h.index_code));
      var planBtnLabel = !activePlan ? '设计划'
        : ((activePlan.exec_mode !== 'legacy' && !activePlan.custom_configured) ? '去设置' : '改计划');
      var out = '<div class="hold-item' + (editing ? ' editing' : '') + '">'
        + '<div class="hold-row"><div class="hold-main"><div class="hold-name"><span class="cell-main">' + esc(h.name) + '</span>'
        + '<span class="tag">' + esc(h.child_label || bucketChildLabel(h.bucket) || h.bucket_label) + '</span></div>'
        + '<div class="cell-sub">' + fundLine + idxTxt + '</div></div>'
        + '<div class="hold-val">' + valueHtml + '<div class="cell-sub">' + weightHtml + '</div></div>'
        + '<div class="hold-ops">'
        + (showPlanBtn ? '<button type="button" class="btn small ' + (activePlan ? 'ghost' : 'primary') + '" data-action="holding-plan" data-id="' + esc(h.id) + '">' + planBtnLabel + '</button>' : '')
        + '<button type="button" class="btn small ghost" data-action="holding-quick-edit" data-id="' + esc(h.id) + '">'
        + (editing ? '收起' : (isCash ? '改金额' : '改份额')) + '</button>'
        + '<button type="button" class="btn small ghost" data-action="holding-edit" data-id="' + esc(h.id) + '">编辑</button></div></div>';
      if (editing) {
        var val = isCash ? (h.amount != null ? h.amount : '') : (h.shares != null ? h.shares : '');
        out += '<div class="quick-edit"><label>' + (isCash ? '金额（元）' : '持有份额') + '</label>'
          + '<input id="quickHoldingInput" type="number" step="' + (isCash ? '0.01' : '0.0001') + '" min="0" inputmode="decimal" value="' + esc(val) + '" aria-label="' + (isCash ? '持有金额' : '持有份额') + '">'
          + '<span class="quick-hint">' + (isCash ? '手工金额' : (h.nav != null ? '最新净值 ' + fmtNav(h.nav) + (h.nav_date ? '（' + esc(h.nav_date) + '）' : '') : '暂无净值')) + '</span>'
          + '<button type="button" class="btn small primary" data-action="holding-quick-save">保存</button>'
          + '<button type="button" class="btn small ghost" data-action="holding-quick-cancel">取消</button></div>';
      }
      return out + '</div>';
    }
    var groups = a.groups || [];
    html += '<div class="hold-list">';
    if (groups.length) {
      groups.forEach(function (g) {
        var ghs = hs.filter(function (h) { return h.group === g.group; });
        html += '<div class="hold-group-head"><div><b>' + esc(g.label) + '</b> '
          + '<span class="muted">' + fmtPct(g.weight, 1) + ' · ¥' + fmtMoney(g.amount, 0) + '</span></div>'
          + '<span class="hold-group-goal">' + esc(topGroupGoal(g)) + ' · ' + esc(topGroupDev(g)) + '</span></div>';
        if (!ghs.length) html += '<div class="empty hold-group-empty">此桶暂无持仓</div>';
        ghs.forEach(function (h) { html += holdingHtml(h); });
      });
    } else {
      hs.forEach(function (h) { html += holdingHtml(h); });
    }
    html += '</div></div>';
    $('#secHoldings').innerHTML = html;
  }

  // ------------------------------------------------------------------ 指数估值（全部只读）
  function renderRecs() {
    var v = S.view, uni = v.universe || [];
    var filter = UI.valFilter || 'all';
    var query = String(UI.valQuery || '').trim().toLowerCase();
    var valType = UI.valType || 'all';
    var sigBy = {};
    (v.signals || []).forEach(function (s) { sigBy[s.index_code] = s; });
    var rows = uni.filter(function (x) {
      if (filter === 'held') return !!x.held;
      if (filter === 'low') return x.comp_pct != null && Number(x.comp_pct) <= 20;
      return true;
    }).filter(function (x) {
      if (valType !== 'all' && (x.type || '') !== valType) return false;
      if (!query) return true;
      return [x.name, x.code, x.type, x.group].some(function (s) {
        return String(s || '').toLowerCase().indexOf(query) >= 0;
      });
    }).slice();
    var types = [];
    uni.forEach(function (x) { if (x.type && types.indexOf(x.type) < 0) types.push(x.type); });
    types.sort(function (a, b) { return String(a).localeCompare(String(b), 'zh'); });
    rows.sort(function (a, b) {
      var va = a.comp_pct == null ? 999 : Number(a.comp_pct);
      var vb = b.comp_pct == null ? 999 : Number(b.comp_pct);
      return (va - vb) || String(a.name || '').localeCompare(String(b.name || ''), 'zh');
    });
    var html = '<div class="card">' + head('指数估值', '未添加的指数只展示估值；买卖档位只对已添加的指数生效。', '');
    html += '<div class="val-tools">'
      + '<input type="search" id="valSearch" class="val-search" placeholder="搜索指数名称 / 代码" aria-label="搜索指数" autocomplete="off" value="' + esc(UI.valQuery || '') + '">'
      + '<select id="valType" class="val-type" aria-label="按指数类型筛选"><option value="all">全部类型</option>'
      + types.map(function (t) { return '<option value="' + esc(t) + '"' + (t === valType ? ' selected' : '') + '>' + esc(t) + '</option>'; }).join('')
      + '</select><div class="chips val-filters">';
    [['all', '全部'], ['held', '已添加'], ['low', '分位≤20']].forEach(function (t) {
      html += '<button type="button" class="btn small ' + (filter === t[0] ? 'primary' : 'ghost') + '" data-action="val-filter" data-filter="' + t[0] + '">' + t[1] + '</button>';
    });
    html += '</div></div>';
    var summary = '共 ' + uni.length + ' 只';
    if (rows.length !== uni.length) summary += ' · 匹配 ' + rows.length + ' 只';
    summary += ' · 按综合分位升序';
    if (rows.length > 30) summary += UI.valShowAll ? ' · 已展开全部' : ' · 默认前 30 条';
    html += '<p class="fine val-note">' + summary + '。综合分位按各指数可用历史长度（近10年 / 近5年 / 近3年 / 上市以来）计算，窗口不同不可直接横比。</p>';
    if (!rows.length) {
      html += '<div class="empty">没有符合条件的指数。</div></div>';
      $('#secRecs').innerHTML = html;
      return;
    }
    var shown = UI.valShowAll ? rows : rows.slice(0, 30);
    html += '<div class="table-wrap"><table><thead><tr><th>指数</th><th>类型</th><th class="num">综合分位</th><th>状态 / 本周操作</th></tr></thead><tbody>';
    shown.forEach(function (x) {
      var s = sigBy[x.code];
      var stat = x.held
        ? '<span class="badge blue">已添加</span>' + (s ? ' <span class="cell-sub">' + esc(signalShortText(s)) + '</span>' : '')
        : '<span class="muted">—</span>';
      if (x.fresh === false) {
        stat += ' <span class="badge amber" title="估值日期超过 10 天未更新，不用于本周信号">估值陈旧</span>';
      }
      html += '<tr><td><div class="cell-main">' + esc(x.name) + '</div><div class="cell-sub"><span class="code">' + esc(x.code) + '</span> · ' + esc(x.history_label || '—') + '</div></td>'
        + '<td>' + esc(x.type || '') + '</td>'
        + '<td class="num nowrap"><b>' + (x.comp_pct != null ? Number(x.comp_pct).toFixed(1) : '—') + '</b><div class="cell-sub">' + esc(x.valuation_date || '') + '</div></td>'
        + '<td>' + stat + '</td></tr>';
    });
    html += '</tbody></table></div>';
    if (rows.length > 30) {
      html += '<div class="btn-row val-more"><button type="button" class="btn small ghost" data-action="val-show-all">'
        + (UI.valShowAll ? '收起，只看前 30 条' : '展开全部 ' + rows.length + ' 只') + '</button></div>';
    }
    html += '</div>';
    $('#secRecs').innerHTML = html;
  }

  // ------------------------------------------------------------------ 交易记录
  function tradeDetail(t) {
    if (t.kind === 'sell_confirm') {
      var parts = (t.details || []).map(function (d) {
        var sh = d.shares_delta != null ? Math.abs(d.shares_delta) : d.shares;
        return esc(d.fund_name || d.name || '') + ' 卖 ¥' + fmtMoney(d.amount) + '（' + fmtMoney(sh, 2) + ' 份 @ ' + fmtNav(d.nav) + (d.nav_date ? '，' + esc(d.nav_date) + ' 净值' : '') + '）';
      });
      var to = (t.meta || {}).proceeds_to;
      return parts.join('；') + (to ? '。回款转入：' + esc(to) : '');
    }
    var m = t.meta || {};
    return '净值日 ' + esc(t.nav_date || '') + ' · 净值 ' + fmtNav(t.nav) + ' · ' + esc(m.fund_name || '') + '（' + esc(m.fund_code || '') + '）'
      + (m.partial ? ' · 弹药不足，按可用金额买入' : '');
  }

  function renderTrades() {
    var v = S.view, trades = v.trades || [];
    var html = '<div class="card">' + head('交易记录', '自动定投与高估卖出确认可撤销；手动改持仓不留流水。', '');
    if (!trades.length) {
      html += '<div class="empty">还没有自动定投或高估卖出记录。</div></div>';
      $('#secTrades').innerHTML = html;
      return;
    }
    html += '<div class="table-wrap"><table><thead><tr><th>时间</th><th>交易</th><th class="num">金额</th><th></th></tr></thead><tbody>';
    trades.forEach(function (t) {
      var tag = t.kind === 'sell_confirm' ? '<span class="badge red">高估卖出</span>'
        : (t.kind === 'dca_custom' ? '<span class="badge green">自定义定投</span>' : '<span class="badge green">自动定投</span>');
      html += '<tr' + (t.reverted ? ' class="row-dim"' : '') + '>'
        + '<td class="nowrap">' + esc(fmtTime(t.at)) + '</td>'
        + '<td><div>' + tag + ' ' + esc(t.description || '') + (t.reverted ? ' <span class="tag">已撤销</span>' : '') + '</div>'
        + '<div class="cell-sub">' + tradeDetail(t) + '</div></td>'
        + '<td class="num">¥' + fmtMoney(t.amount) + '</td>'
        + '<td class="right">' + (t.reverted ? '<span class="muted">—</span>' : '<button type="button" class="btn small danger" data-action="trade-undo" data-id="' + esc(t.id) + '">撤销</button>') + '</td></tr>';
    });
    html += '</tbody></table></div></div>';
    $('#secTrades').innerHTML = html;
  }

  // ------------------------------------------------------------------ 设置
  function renderSettings() {
    var v = S.view, st = S.state, s = st.settings || {}, d = v.data || {}, u = v.unit;
    var sq = u.dca_mode === 'sq40';
    var auto = !sq && !(u.a0_mode === 'fixed');
    var a0Now = Number(u.a0) > 0 ? u.a0 : (Number((v.allocation || {}).total) || 0);
    var classicHint = '当前 U = ' + (u.unit > 0 ? '¥' + fmtMoney(u.unit_display) : '—') + '（'
      + esc(u.source === 'override' ? '自定义覆盖' : (u.a0_mode === 'auto' ? (u.a0_locked ? 'A0 自动（本季已锁定）' : 'A0 自动（按当前总资产预览）') : 'A0 固定') + ' × 0.5% × 12 ÷ 52' + (u.a0 > 0 ? '，A0 = ¥' + fmtMoney(u.a0) : '')) + '）。';
    var html = '<div class="card">' + head('计划与设置', '定投参考口径与数据备份；数据只保存在本机。', '');
    html += '<div class="settings-grid">';
    html += '<div class="form-card"><h3>定投金额</h3>';
    if (sq) {
      html += '<div class="rule-readonly"><span class="u-badge">SQ40</span><b>按参与只数 N 定每只基数</b></div>'
        + '<p class="form-hint" id="setPreviewSq40">' + sq40PreviewText(a0Now) + '</p>'
        + '<details class="help"><summary>SQ40 口径与计算（只决定参考金额）</summary>'
        + '<p>SQ40 为默认规则：A0 每季度按当时总资产锁定一次（当季首个处理周锁定，季内买入、涨跌和新资金都不改变），不需要手填；只决定每份金额，不会自动扣款；数据保存在本机仓库 data/ 下的忽略文件里。</p>'
        + '<p>每只每月 1 份基数 = 锁定 A0 × 0.4% ÷ √N；当周每份 U = 月基数 × 12 ÷ 52。A0 在每季首个处理周按当时总资产（三桶全部持仓合计）锁定一次，季内不变；本季未锁定时显示的是按当前总资产预览。</p>'
      + '<p>SQ40 口径：N = 参与中（未暂停、已过生效周）的去重指数只数，钳在 3–8；每月首个数据周锁定，月中进出下月才改基数。A0 每季首个处理周锁定，季内不再随总资产变化。退出定投后不再计入 N，持仓留在桶里等回本或高估卖出。每份金额维持 10 元取整；ammo 限额、地板、p ≥ 80 六周卖出等硬约束沿用现行。新计划保存后从下一个定投日生效。</p></details>';
    } else {
      html += '<div class="notice-inline"><span>当前为旧版 classic 口径，仅用于旧备份兼容；新同步和新状态默认使用 SQ40。</span></div>'
        + '<div id="classicDcaFields">'
        + '<div class="form-row"><label><input id="setA0Auto" type="checkbox"' + (auto ? ' checked' : '') + '> A0 每季度自动按当时总资产锁定（取消则用固定 A0）</label></div>'
        + '<div class="form-row" id="a0FixedRow"' + (auto ? ' style="display:none"' : '') + '><label>固定 A0（元）</label><input id="setA0" type="number" step="0.01" min="0" value="' + (Number(s.initial_asset) > 0 ? esc(s.initial_asset) : '') + '" placeholder="例如 100000"></div>'
        + '<div class="form-row"><label>自定义每份 U（元，留空按公式）</label><input id="setU" type="number" step="0.01" min="0" value="' + (s.unit_override != null ? esc(s.unit_override) : '') + '" placeholder="留空 = A0 × 0.5% × 12 ÷ 52"></div>'
        + '<p class="form-hint" id="setPreview">' + classicHint + '</p>'
        + '</div>'
        + '<button type="button" class="btn primary small" data-action="save-settings">保存设置</button>';
    }
    html += '</div>';
    html += '<div class="form-card"><h3>数据与备份</h3><ul class="kv">'
      + '<li><span>估值数据基准</span><b>' + esc(d.asof || '—') + '</b></li>'
      + '<li><span>data.js 更新</span><b>' + esc(d.mtime ? fmtTime(d.mtime) : '—') + '</b></li>'
      + '<li><span>页面最近同步</span><b>' + (S.lastSync ? esc(fmtTime(S.lastSync)) : '—') + '</b></li>'
      + '<li><span>净值缓存有效期</span><b>' + esc(s.nav_ttl_hours != null ? s.nav_ttl_hours : 3) + ' 小时（自动）</b></li>'
      + '</ul><div class="btn-row">'
      + '<button type="button" class="btn ghost small" data-action="sync">立即同步</button>'
      + '<button type="button" class="btn ghost small" data-action="force-nav">强制刷新净值</button>'
      + '<button type="button" class="btn ghost small" data-action="export-backup">导出备份</button>'
      + '<button type="button" class="btn ghost small" data-action="import-backup">导入备份</button></div>'
      + '<p class="form-hint">净值来自天天基金 pingzhongdata 的单位净值，非复权；申购费、赎回费与现金分红不自动入账，有分红或拆分请手动改份额，或按市值重新折算。备份是完整 JSON（持仓、计划、设置、交易记录）。</p></div>';
    html += '</div>';
    html += '<p class="fine disclaimer">' + esc(v.disclaimer || '历史业绩不代表未来，不构成投资建议。') + ' 本页是本地记账与规则参考，不改变生产评分、榜单与导出；交易以基金公司确认单为准。</p></div>';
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
    if (!lk || !lk.code) return '输入 6 位基金代码后自动识别基金名称、分类和跟踪指数；识别不对可手动修改。';
    var out = lk.name ? ('已识别：' + lk.name) : ('基金 ' + lk.code);
    if (lk.nav != null) out += ' · 最新净值 ' + fmtNav(lk.nav) + '（' + (lk.nav_date || '—') + '）';
    if (lk.bucket_label || lk.child_label) {
      out += ' · ' + (lk.child_label || bucketChildLabel(lk.bucket) || lk.bucket_label);
      if (lk.bucket === 'ammo_index') out += lk.index_code ? (' → ' + (lk.index_name || lk.index_code)) : ' · 未找到匹配指数，请手动选择';
      if (lk.auto) out += '（自动识别，可改）';
    }
    return out;
  }

  function openHoldingModal(holdingId, prefill) {
    var hs = (S.state && S.state.holdings) || [];
    var existing = holdingId ? hs.find(function (h) { return h.id === holdingId; }) : null;
    var pf = prefill || {};
    var h = existing || {
      kind: 'fund', code: pf.code || '', name: pf.name || '', bucket: pf.bucket || 'ammo_active',
      shares: null, amount: null, index_code: pf.index_code || '', note: ''
    };
    // 新版不再支持手动添加现金；仅旧数据里的现金占位可继续编辑/删除。
    var kind = (h.kind === 'cash' && !h.code) ? 'cash' : 'fund';
    var lookup = (kind === 'fund' && h.code) ? {
      code: h.code, name: h.name || '', nav: null, nav_date: null,
      bucket: h.bucket, bucket_label: '', index_code: h.index_code || '', index_name: '', auto: false
    } : null;
    UI.modal = { type: 'holding', id: holdingId || null, lookup: lookup, kind: kind };

    var buckets = (S.view && S.view.buckets) || [];
    function bucketOption(b) {
      return '<option value="' + esc(b.bucket) + '"' + (b.bucket === h.bucket ? ' selected' : '') + '>' + esc(b.child_label || b.label) + '</option>';
    }
    var groupOrder = [];
    buckets.forEach(function (b) { if (b.group && groupOrder.indexOf(b.group) < 0) groupOrder.push(b.group); });
    var bucketOpts = groupOrder.length
      ? groupOrder.map(function (gid) {
        var kids = buckets.filter(function (b) { return b.group === gid; });
        return '<optgroup label="' + esc(kids[0].group_label || gid) + '">' + kids.map(bucketOption).join('') + '</optgroup>';
      }).join('')
      : buckets.map(bucketOption).join('');
    var uni = (S.view && S.view.universe) || [];
    var indexOpts = '<option value="">未绑定（不产生买卖信号）</option>' + uni.map(function (x) {
      return '<option value="' + esc(x.code) + '"' + (x.code === (h.index_code || '') ? ' selected' : '') + '>' + esc(x.name) + '（' + esc(x.code) + '）· ' + esc(x.type || '') + ' · 分位 ' + (x.comp_pct != null ? Number(x.comp_pct).toFixed(1) : '—') + '</option>';
    }).join('');

    var body = ['<h3>' + (existing ? '编辑持仓' : '添加持仓') + '</h3>'];
    if (kind === 'cash') {
      body.push(
        '<p class="form-hint">这是旧版的现金占位记录，只可编辑或删除；新逻辑不再使用现金仓位。</p>',
        '<div class="form-row"><label>名称</label><input id="hf_cashname" type="text" maxlength="40" value="' + esc(h.name || '') + '"></div>',
        '<div class="form-row"><label>金额（元）</label><input id="hf_amount" type="number" step="0.01" min="0" value="' + (h.amount != null ? esc(h.amount) : '') + '"></div>',
        '<div class="form-row"><label>分类</label><select id="hf_bucket">' + bucketOpts + '</select></div>'
      );
    } else {
      body.push(
        '<div class="form-row"><label>基金代码</label><div class="inline"><input id="hf_code" type="text" inputmode="numeric" maxlength="6" autocomplete="off" placeholder="6 位数字，如 025497" value="' + esc(h.code || '') + '"><button type="button" class="btn ghost small" data-action="lookup-fund">识别</button></div><div id="hf_lookup" class="form-hint">' + esc(lookupHtml(lookup)) + '</div></div>',
        '<div class="form-row"><label>基金名称</label><input id="hf_name" type="text" maxlength="60" placeholder="自动填入" value="' + esc(h.name || '') + '"></div>',
        '<div class="form-row two"><div><label>持有份额</label><input id="hf_shares" type="number" step="0.0001" min="0" placeholder="按份额" value="' + (existing && h.shares != null ? esc(h.shares) : '') + '"></div>'
          + '<div><label>或按市值折算（元）</label><input id="hf_value" type="number" step="0.01" min="0" placeholder="按最新净值折算份额"></div></div>',
        '<p class="form-hint">份额和市值填一个即可；新基金可留空表示 0 份（先建计划）。</p>',
        '<div class="form-row two"><div><label>分类</label><select id="hf_bucket">' + bucketOpts + '</select></div>'
          + '<div id="hf_index_wrap"><label>跟踪指数</label><select id="hf_index">' + indexOpts + '</select></div></div>'
      );
    }
    body.push(
      '<div class="form-row"><label>备注（可选）</label><input id="hf_note" type="text" maxlength="80" value="' + esc(h.note || '') + '"></div>',
          '<details class="help"><summary>保存说明</summary><p>分类和跟踪指数自动识别，不对可手动改。保存指数基金时会一并创建计划（同一指数只保留一个计划）；保存后请在定投计划设置周期和每期金额，从下一个定投日开始自动记账。</p></details>',
      '<div class="form-actions">'
      + (existing ? '<button type="button" class="btn danger" data-action="holding-delete" data-id="' + esc(existing.id) + '">删除持仓</button>' : '')
      + '<button type="button" class="btn primary" data-action="holding-save">保存</button><button type="button" class="btn ghost" data-action="modal-close">取消</button></div>'
    );
    openModal(body.join(''));
    updateHoldingModalFields();
  }

  function updateHoldingModalFields() {
    var box = $('#modalBody');
    if (!box) return;
    var bucketEl = box.querySelector('#hf_bucket');
    var bucket = bucketEl ? bucketEl.value : '';
    var iw = box.querySelector('#hf_index_wrap');
    if (iw) iw.classList.toggle('hidden', bucket !== 'ammo_index');
  }

  async function lookupForModal() {
    var box = $('#modalBody');
    if (!box) return;
    var codeEl = box.querySelector('#hf_code');
    var lkEl = box.querySelector('#hf_lookup');
    var code = (codeEl ? codeEl.value : '').trim();
    if (!/^\d{6}$/.test(code)) { toast('请输入 6 位基金代码', 'err'); return; }
    if (lkEl) lkEl.textContent = '自动识别中…';
    try {
      var j = await api('/api/fund?code=' + encodeURIComponent(code));
      if (!j || !j.ok) throw new Error((j && j.error) || '识别失败');
      var cur = box.querySelector('#hf_code');
      if (!cur || cur.value.trim() !== code) return;  // 等待期间代码已改
      var lk = {
        code: code, name: j.name || code, nav: j.nav, nav_date: j.nav_date,
        bucket: j.bucket, bucket_label: j.bucket_label,
        child_label: j.child_label || bucketChildLabel(j.bucket), index_code: j.index_code || '',
        index_name: j.index_name || '', auto: true
      };
      if (UI.modal) UI.modal.lookup = lk;
      var nameEl = box.querySelector('#hf_name');
      if (nameEl && (!nameEl.value.trim() || /^\d{6}$/.test(nameEl.value.trim()))) nameEl.value = lk.name;
      var bEl = box.querySelector('#hf_bucket');
      if (bEl && j.bucket) bEl.value = j.bucket;
      var iSel = box.querySelector('#hf_index');
      if (iSel) {
        var want = (j.bucket === 'ammo_index' && j.index_code) ? j.index_code : '';
        var ok = Array.prototype.some.call(iSel.options, function (o) { return o.value === want && want !== ''; });
        iSel.value = ok ? want : '';
      }
      updateHoldingModalFields();
      if (lkEl) lkEl.textContent = lookupHtml(lk) + (j.refresh_error ? '（净值刷新失败，使用缓存）' : '');
    } catch (err) {
      var msg = err && err.message ? err.message : String(err);
      if (lkEl) lkEl.textContent = '识别失败：' + msg;
      toast('识别失败：' + msg, 'err');
    }
  }

  async function saveHoldingFromModal() {
    var box = $('#modalBody');
    if (!box) return;
    var mode = UI.modal || { type: 'holding', id: null, lookup: null, kind: 'fund' };
    var kind = mode.kind === 'cash' ? 'cash' : 'fund';
    var bucketEl = box.querySelector('#hf_bucket');
    var bucket = bucketEl ? bucketEl.value : 'ammo_cash';
    var noteEl = box.querySelector('#hf_note');
    var note = noteEl ? (noteEl.value || '').trim() : '';
    var id = mode.id || newId('h');
    var holding;

    if (kind === 'cash') {
      var cashName = (box.querySelector('#hf_cashname').value || '').trim() || '旧版现金占位';
      var amount = parseNum(box.querySelector('#hf_amount').value);
      if (amount == null || amount < 0) { toast('金额需为 ≥0 的数字', 'err'); return; }
      holding = { id: id, kind: 'cash', code: '', name: cashName.slice(0, 60), bucket: bucket, shares: null, amount: Math.round(amount * 100) / 100, index_code: null, note: note };
    } else {
      var code = (box.querySelector('#hf_code').value || '').trim();
      if (!/^\d{6}$/.test(code)) { toast('基金代码需为 6 位数字', 'err'); return; }
      var lk = mode.lookup;
      if (!lk || lk.code !== code || !lk.name || lk.nav == null) {
        var jq = await api('/api/fund?code=' + encodeURIComponent(code));
        if (jq && jq.ok === false) { toast(jq.error || '基金识别失败', 'err'); return; }
        lk = { code: code, name: jq.name || (lk && lk.code === code && lk.name) || code, nav: jq.nav, nav_date: jq.nav_date };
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
      } else if (!mode.id) {
        shares = 0;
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
    if (mode.id && removed.length) {
      if (!window.confirm('该持仓的分类或跟踪指数已改动，将删除其名下 ' + removed.length + ' 个不再匹配的定投计划，是否继续？')) return;
    }
    var wantAutoPlan = holding.bucket === 'ammo_index' && holding.index_code
      && !nextPlans.some(function (p) { return p.active && p.holding_id === holding.id && p.index_code === holding.index_code; });
    var canAutoPlan = wantAutoPlan && !nextPlans.some(function (p) { return p.active && p.index_code === holding.index_code; });
    var payload = { holdings: nextHoldings, plans: nextPlans };
    if (canAutoPlan) {
      payload.auto_plan_holding_id = holding.id;
      payload.auto_plan_asof = (S.view && S.view.data && S.view.data.asof) || '';
    }
    var j = await persist(payload);
    if (j) {
      closeModal();
      if (canAutoPlan) toast('已保存，并创建定投计划；请到计划里点「修改」设置周期和每期金额', 'ok');
    }
  }

  async function identifyUnbound() {
    var list = ((S.state && S.state.holdings) || []).filter(function (h) {
      return h.kind !== 'cash' && h.bucket === 'ammo_index' && !h.index_code;
    });
    if (!list.length) { toast('没有未绑定指数的持仓', 'info'); return; }
    var items = list.map(function (h) { return { id: h.id, code: h.code, name: h.name }; });
    var j = await api('/api/classify', { method: 'POST', body: { items: items } });
    var byId = {};
    (j.items || []).forEach(function (x) { byId[x.id] = x; });
    var ids = {};
    list.forEach(function (h) { ids[h.id] = 1; });
    var changedCount = 0, bound = 0, needChoose = 0;
    var nextHoldings = ((S.state && S.state.holdings) || []).slice().map(function (h) {
      var d = byId[h.id];
      if (!d || (h.code || '') !== d.code) return h;
      var newIx = d.bucket === 'ammo_index' ? (d.index_code || null) : null;
      if (h.bucket !== d.bucket || (h.index_code || null) !== (newIx || null)) changedCount += 1;
      if (d.bucket === 'ammo_index' && newIx) bound += 1;
      if (d.bucket === 'ammo_index' && !newIx) needChoose += 1;
      return Object.assign({}, h, { bucket: d.bucket, index_code: newIx });
    });
    var newMap = {};
    nextHoldings.forEach(function (h) { newMap[h.id] = h; });
    var nextPlans = ((S.state && S.state.plans) || []).filter(function (p) {
      if (!ids[p.holding_id]) return true;
      var nh = newMap[p.holding_id];
      return nh && nh.bucket === 'ammo_index' && nh.index_code && p.index_code === nh.index_code;
    });
    var skipped = 0;
    var asof = (S.view && S.view.data && S.view.data.asof) || '';
    nextHoldings.forEach(function (h) {
      if (!ids[h.id] || h.bucket !== 'ammo_index' || !h.index_code) return;
      if (nextPlans.some(function (p) { return p.active && p.index_code === h.index_code; })) { skipped += 1; return; }
      nextPlans.push({
        id: newId('p'), holding_id: h.id, index_code: h.index_code, source: 'external',
        ammo_holding_id: null, active: true, created_at: new Date().toISOString(), start_asof: asof, note: ''
      });
    });
    var jj = await persist({ holdings: nextHoldings, plans: nextPlans });
    if (jj) {
      var msg = '已重新识别 ' + changedCount + ' 条';
      if (bound) msg += '，绑定指数 ' + bound + ' 条并创建计划（指数已有活跃计划则跳过）';
      if (needChoose) msg += '，' + needChoose + ' 条需手动选择指数';
      toast(msg, changedCount ? 'ok' : 'info');
    }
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
    if (j) {
      if (UI.modal && UI.modal.type === 'holding' && UI.modal.id === id) closeModal();
      toast('已删除持仓', 'ok');
    }
  }

  // 只改份额（现金旧记录改金额）；返回新的 holding 对象，不修改入参。
  function quickEditPatch(h, raw) {
    var n = parseNum(raw);
    if (n == null || n < 0) throw new Error(h && h.kind === 'cash' ? '金额需为 ≥0 的数字' : '份额需为 ≥0 的数字');
    if (h.kind === 'cash') return Object.assign({}, h, { amount: Math.round(n * 100) / 100 });
    return Object.assign({}, h, { shares: Math.round(n * 1e6) / 1e6 });
  }

  async function saveQuickHolding() {
    var id = UI.quickEditId;
    var h = ((S.state && S.state.holdings) || []).find(function (x) { return x.id === id; });
    var input = $('#quickHoldingInput');
    if (!h || !input) return;
    var patched;
    try {
      patched = quickEditPatch(h, input.value);
    } catch (err) {
      toast(err && err.message ? err.message : String(err), 'err');
      return;
    }
    var next = (S.state.holdings || []).map(function (x) { return x.id === id ? patched : x; });
    var j = await persist({ holdings: next });
    if (j) {
      UI.quickEditId = null;
      render();
    }
  }

  // ------------------------------------------------------------------ 新建定投计划
  var SCHEDULE_FREQS = [['daily', '每日'], ['weekly', '每周'], ['monthly', '每月']];
  var WEEKDAY_LABELS = { 1: '周一', 2: '周二', 3: '周三', 4: '周四', 5: '周五', 6: '周六', 7: '周日' };

  function planStartDate() {
    var d = (S.view && S.view.data) || {};
    return d.today || d.asof || new Date().toISOString().slice(0, 10);
  }

  function scheduleFieldsHtml(prefix, freq, weekday, monthday) {
    freq = ['daily', 'weekly', 'monthly'].indexOf(freq) >= 0 ? freq : 'weekly';
    weekday = Number(weekday) >= 1 && Number(weekday) <= 7 ? Number(weekday) : 5;
    monthday = Number(monthday) >= 1 && Number(monthday) <= 31 ? Number(monthday) : 1;
    var freqOpts = SCHEDULE_FREQS.map(function (x) {
      return '<option value="' + x[0] + '"' + (x[0] === freq ? ' selected' : '') + '>' + x[1] + '</option>';
    }).join('');
    var wdOpts = [1, 2, 3, 4, 5, 6, 7].map(function (d) {
      return '<option value="' + d + '"' + (d === weekday ? ' selected' : '') + '>' + WEEKDAY_LABELS[d] + '</option>';
    }).join('');
    return '<div class="form-row"><label>定投周期</label><select id="' + prefix + '_freq">' + freqOpts + '</select></div>'
      + '<div class="form-row' + (freq === 'weekly' ? '' : ' hidden') + '" id="' + prefix + '_weekday_wrap"><label>每周几定投</label><select id="' + prefix + '_weekday">' + wdOpts + '</select></div>'
      + '<div class="form-row' + (freq === 'monthly' ? '' : ' hidden') + '" id="' + prefix + '_monthday_wrap"><label>每月几号定投</label><input id="' + prefix + '_monthday" type="number" min="1" max="31" step="1" value="' + monthday + '"><div class="form-hint">选 29 / 30 / 31 号时，没有该日的月份按当月月末计算。</div></div>';
  }

  function syncScheduleFields(prefix) {
    var f = $('#' + prefix + '_freq');
    if (!f) return;
    var ww = $('#' + prefix + '_weekday_wrap'), mw = $('#' + prefix + '_monthday_wrap');
    if (ww) ww.classList.toggle('hidden', f.value !== 'weekly');
    if (mw) mw.classList.toggle('hidden', f.value !== 'monthly');
  }

  function bindScheduleFields(prefix) {
    var f = $('#' + prefix + '_freq');
    if (f) f.addEventListener('change', function () { syncScheduleFields(prefix); });
    syncScheduleFields(prefix);
  }

  function readSchedule(prefix) {
    var f = $('#' + prefix + '_freq');
    var freq = f ? f.value : 'weekly';
    if (['daily', 'weekly', 'monthly'].indexOf(freq) < 0) {
      toast('请选择定投周期（每日 / 每周 / 每月）', 'err');
      return null;
    }
    var weekday = 0, monthday = 0;
    if (freq === 'weekly') {
      var w = $('#' + prefix + '_weekday');
      weekday = w ? Number(w.value) : 5;
      if (!(weekday >= 1 && weekday <= 7 && Math.floor(weekday) === weekday)) {
        toast('请选择每周几定投（周一到周日）', 'err');
        return null;
      }
    } else if (freq === 'monthly') {
      var m = $('#' + prefix + '_monthday');
      monthday = m ? Number(m.value) : 1;
      if (!(monthday >= 1 && monthday <= 31 && Math.floor(monthday) === monthday)) {
        toast('请填写每月几号定投（1–31）', 'err');
        return null;
      }
    }
    return { freq: freq, weekday: weekday, monthday: monthday };
  }

  function scheduleLabelOf(p) {
    return p.custom_schedule_label || p.custom_freq_label || '自定义';
  }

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
    var isActiveFund = h.bucket === 'ammo_active';
    var wrap = $('#pl_index_wrap');
    if (wrap) wrap.classList.toggle('hidden', isActiveFund);
    if (isActiveFund) {
      sel.value = '';
      sel.disabled = true;
      var ahint = $('#pl_index_hint');
      if (ahint) ahint.textContent = '主动权益基金没有估值信号，按固定周期和金额自动记账。';
      return;
    }
    if (h.index_code) {
      sel.value = h.index_code;
      sel.disabled = true;
    } else {
      sel.disabled = false;
    }
    var hint = $('#pl_index_hint');
    if (hint) hint.textContent = h.index_code ? '该持仓已绑定跟踪指数；如需更换请到持仓里编辑。' : '该持仓尚未绑定指数；这里选择的指数会在保存时写回该持仓。';
  }

  function openPlanModal(holdingId, opts) {
    opts = opts || {};
    var editing = null;
    if (opts.editPlanId) {
      editing = ((S.state && S.state.plans) || []).find(function (p) { return p.id === opts.editPlanId; });
      if (!editing) { toast('找不到这个定投计划', 'err'); return; }
    }
    var hs = ((S.state && S.state.holdings) || []).filter(function (h) {
      return h.bucket === 'ammo_index' || h.bucket === 'ammo_active';
    });
    if (!hs.length) {
      toast('还没有可定投的持仓：先添加一只指数基金或主动权益基金', 'err');
      openHoldingModal(null, { bucket: 'ammo_index', index_code: opts.index_code || '' });
      return;
    }
    var selId = editing ? editing.holding_id
      : (holdingId || (opts.index_code ? ((hs.find(function (h) { return h.index_code === opts.index_code; }) || {}).id) : '') || hs[0].id);
    if (!hs.some(function (h) { return h.id === selId; })) selId = hs[0].id;
    var selH = hs.find(function (h) { return h.id === selId; });
    var uni = (S.view && S.view.universe) || [];
    UI.modal = { type: 'plan', editPlanId: editing ? editing.id : null };

    var holdingOpts = hs.map(function (h) {
      var idx = uni.find(function (u) { return u.code === h.index_code; });
      var kindTxt = h.bucket === 'ammo_active' ? '主动权益（无估值信号）' : (idx ? idx.name : (h.index_code || '未绑定指数'));
      return '<option value="' + esc(h.id) + '"' + (h.id === selId ? ' selected' : '') + '>' + esc((h.name || h.code) + (h.code ? '（' + h.code + '）' : '')) + ' · ' + esc(kindTxt) + '</option>';
    }).join('');
    var preIndex = editing ? (editing.index_code || selH.index_code || '') : (selH.index_code || opts.index_code || '');
    var indexOpts = '<option value="">请选择跟踪指数</option>' + uni.map(function (x) {
      return '<option value="' + esc(x.code) + '"' + (x.code === preIndex ? ' selected' : '') + '>' + esc(x.name) + '（' + esc(x.code) + '）· ' + esc(x.type || '') + ' · 分位 ' + (x.comp_pct != null ? Number(x.comp_pct).toFixed(1) : '—') + '</option>';
    }).join('');
    var ammoHolds = ((S.state && S.state.holdings) || []).filter(function (h) { return h.bucket === 'ammo_cash'; });
    var ammoOpts = '<option value="">自动按各弹药·债券基金金额比例扣款</option>' + ammoHolds.map(function (h) {
      return '<option value="' + esc(h.id) + '">' + esc(h.name || h.code || h.id) + '（' + (h.kind === 'cash' ? '¥' + fmtMoney(h.amount) : esc(h.code)) + '）</option>';
    }).join('');

    var preFreq = editing && ['daily', 'weekly', 'monthly'].indexOf(editing.custom_freq) >= 0 ? editing.custom_freq : 'weekly';
    var preAmount = editing && Number(editing.custom_amount) > 0 ? editing.custom_amount : '';
    var preSource = editing && editing.source === 'ammo' ? 'ammo' : 'external';
    var preAmmo = editing && editing.ammo_holding_id ? editing.ammo_holding_id : '';
    if (preAmmo) {
      ammoOpts = '<option value="">自动按各弹药·债券基金金额比例扣款</option>' + ammoHolds.map(function (h) {
        return '<option value="' + esc(h.id) + '"' + (h.id === preAmmo ? ' selected' : '') + '>' + esc(h.name || h.code || h.id) + '（' + (h.kind === 'cash' ? '¥' + fmtMoney(h.amount) : esc(h.code)) + '）</option>';
      }).join('');
    }
    var preWeekday = editing && editing.custom_weekday ? editing.custom_weekday : 5;
    var preMonthday = editing && editing.custom_monthday ? editing.custom_monthday : 1;
    openModal([
      '<h3>' + (editing ? '修改定投计划' : '新建定投计划') + '</h3>',
      '<div class="form-row"><label>持仓基金（弹药·已投指数 / 主动权益）</label><select id="pl_holding">' + holdingOpts + '</select></div>',
      '<div class="form-row" id="pl_index_wrap"><label>跟踪指数（估值分位来源）</label><select id="pl_index"' + (preIndex && selH.index_code ? ' disabled' : '') + '>' + indexOpts + '</select><div class="form-hint" id="pl_index_hint"></div></div>',
      scheduleFieldsHtml('pl', preFreq, preWeekday, preMonthday),
      '<div class="form-row"><label>每期定投金额（元）</label><input id="pl_amount" type="number" min="1" step="100" placeholder="例如 500" value="' + esc(preAmount) + '"><div class="form-hint">实际自动记账按这个周期和金额（≥1 元，保留到分）；SQ40 档位、基数与参考金额只展示，不参与实际扣款。</div></div>',
      '<div class="form-row"><label>定投资金来源</label><select id="pl_source"><option value="external"' + (preSource === 'external' ? ' selected' : '') + '>外部结余（每月新增投入）</option><option value="ammo"' + (preSource === 'ammo' ? ' selected' : '') + '>弹药·债券基金（从里面扣）</option></select></div>',
      '<div class="form-row hidden" id="pl_ammo_wrap"><label>优先扣款来源（可选）</label><select id="pl_ammo">' + ammoOpts + '</select></div>',
      '<p class="form-hint">保存后从今天之后的第一个定投日开始自动检查（今天即使是指定的定投日也不追溯；当前日期 ' + esc(planStartDate()) + '）。每日按自然日；每周按所选周几；每月按所选几号（该月没有这一天按月末）。定投日之后第一条公布净值时，把固定金额买入记入本页模拟持仓与交易记录（不会向基金公司下单，可在交易记录撤销）。同一指数或同一只主动权益基金只允许一个进行中的计划；主动权益基金不看估值，按固定金额定投。</p>',
      '<div class="form-actions"><button type="button" class="btn primary" data-action="plan-save">' + (editing ? '保存修改' : '保存并应用') + '</button><button type="button" class="btn ghost" data-action="modal-close">取消</button></div>'
    ].join(''));

    $('#pl_source').addEventListener('change', updatePlanModalFields);
    $('#pl_holding').addEventListener('change', function () {
      var hid = $('#pl_holding').value;
      var h = ((S.state && S.state.holdings) || []).find(function (x) { return x.id === hid; });
      var sel = $('#pl_index');
      if (!h || !sel) return;
      if (h.bucket !== 'ammo_active') {
        if (h.index_code) { sel.value = h.index_code; sel.disabled = true; }
        else { sel.disabled = false; }
      }
      onPlanHoldingChange();
    });
    bindScheduleFields('pl');
    updatePlanModalFields();
    onPlanHoldingChange();
  }

  async function savePlanFromModal() {
    var editingId = UI.modal && UI.modal.type === 'plan' ? UI.modal.editPlanId : null;
    var hid = $('#pl_holding') ? $('#pl_holding').value : '';
    var h = ((S.state && S.state.holdings) || []).find(function (x) { return x.id === hid; });
    if (!h) { toast('请选择持仓', 'err'); return; }
    var isActiveFund = h.bucket === 'ammo_active';
    if (!isActiveFund && h.bucket !== 'ammo_index') {
      toast('只有指数基金或主动权益基金持仓可以建定投计划', 'err'); return;
    }
    var indexCode = '';
    if (!isActiveFund) {
      var sel = $('#pl_index');
      indexCode = ((sel && sel.value) || h.index_code || '').trim();
      if (!indexCode) { toast('请选择跟踪指数', 'err'); return; }
      if (h.index_code && h.index_code !== indexCode) { toast('与持仓绑定的跟踪指数不一致，请先编辑持仓', 'err'); return; }
      var uni = (S.view && S.view.universe) || [];
      if (!uni.some(function (u) { return u.code === indexCode; })) { toast('估值库里找不到该指数', 'err'); return; }
    }
    if ((S.state.plans || []).some(function (p) {
      if (p.id === editingId || !p.active) return false;
      if (!isActiveFund) return p.index_code === indexCode;
      if (p.holding_id === hid) return true;
      var curCode = String(h.code || '').trim();
      if (!curCode) return false;
      var ph = ((S.state && S.state.holdings) || []).find(function (x) { return x.id === p.holding_id; }) || {};
      return String(ph.code || '').trim() === curCode;
    })) {
      toast(isActiveFund ? '该基金已有一个进行中的定投计划，同一只基金只保留一个'
        : '该指数已有一个进行中的定投计划，同一指数只保留一个', 'err');
      return;
    }
    var sched = readSchedule('pl');
    if (!sched) return;
    var amount = Number($('#pl_amount') ? $('#pl_amount').value : '');
    if (!isFinite(amount) || amount < 1) { toast('请填写不少于 1 元的每期定投金额', 'err'); return; }
    if (amount > 10000000) { toast('每期定投金额过大（上限 1000 万元）', 'err'); return; }
    amount = Math.round(amount * 100) / 100;
    var source = $('#pl_source').value === 'ammo' ? 'ammo' : 'external';
    var ammoHoldingId = null;
    if (source === 'ammo') {
      var aSel = $('#pl_ammo');
      ammoHoldingId = (aSel && aSel.value) || null;
    }
    var startDate = planStartDate();
    var nextHoldings = (S.state.holdings || []).slice();
    var pos = nextHoldings.findIndex(function (x) { return x.id === hid; });
    if (!isActiveFund && pos >= 0 && !nextHoldings[pos].index_code) {
      nextHoldings[pos] = Object.assign({}, nextHoldings[pos], { index_code: indexCode });
    }
    var nextPlans = (S.state.plans || []).slice();
    if (editingId) {
      var posPlan = nextPlans.findIndex(function (x) { return x.id === editingId; });
      if (posPlan < 0) { toast('找不到这个定投计划', 'err'); return; }
      nextPlans[posPlan] = Object.assign({}, nextPlans[posPlan], {
        holding_id: hid, index_code: indexCode, source: source, ammo_holding_id: ammoHoldingId,
        exec_mode: 'custom', custom_freq: sched.freq, custom_weekday: sched.weekday,
        custom_monthday: sched.monthday, custom_amount: amount,
        start_asof: startDate || nextPlans[posPlan].start_asof || ''
      });
    } else {
      nextPlans.push({
        id: newId('p'), holding_id: hid, index_code: indexCode, source: source,
        ammo_holding_id: ammoHoldingId, active: true,
        created_at: new Date().toISOString(), start_asof: startDate, note: '',
        exec_mode: 'custom', custom_freq: sched.freq, custom_weekday: sched.weekday,
        custom_monthday: sched.monthday, custom_amount: amount
      });
    }
    var j = await persist({ holdings: nextHoldings, plans: nextPlans });
    if (j) closeModal();
  }

  function openBatchPlanSetup() {
    var pending = ((S.view && S.view.plans) || []).filter(function (p) {
      return p.active && p.exec_mode !== 'legacy' && !p.custom_configured;
    });
    if (!pending.length) { toast('没有待设置周期和金额的计划', 'ok'); return; }
    UI.modal = { type: 'batch-plan' };
    var rows = pending.map(function (p) {
      return '<label class="batch-item"><input type="checkbox" class="batch-pick" value="' + esc(p.id) + '" checked>'
        + '<span><b>' + esc(p.fund_name) + '</b><small>' + esc(p.fund_code || '') + ' → ' + esc(p.index_name || '') + '</small></span></label>';
    }).join('');
    openModal([
      '<h3>统一设置定投计划</h3>',
      '<p class="form-hint">只列出还没设置周期和金额的 ' + pending.length + ' 只计划（含主动权益基金）。勾选要一起设置的；已设置好的计划不受影响。每只都按同一个周期和金额填入，之后仍可逐只修改。</p>',
      '<div class="batch-list" id="batchPlanList">' + rows + '</div>',
      scheduleFieldsHtml('bpl', 'weekly', 5, 1),
      '<div class="form-row"><label>每只每期金额（元）</label><input id="bpl_amount" type="number" min="1" step="100" placeholder="例如 500"><div class="form-hint">每只都按这个金额自动记账（≥1 元，保留到分）；资金来源沿用各计划原来的设置。</div></div>',
      '<p class="form-hint">保存后，选中的计划从今天之后的第一个定投日开始自动检查，今天不追溯（当前日期 ' + esc(planStartDate()) + '）。之后想给不同基金设不同周期或金额，可在计划列表里逐只修改。</p>',
      '<div class="form-actions"><button type="button" class="btn primary" data-action="batch-plan-save">保存并应用</button><button type="button" class="btn ghost" data-action="modal-close">取消</button></div>'
    ].join(''));
    bindScheduleFields('bpl');
  }

  async function saveBatchPlanFromModal() {
    var picked = {};
    var count = 0;
    document.querySelectorAll('#batchPlanList input.batch-pick:checked').forEach(function (cb) {
      if (cb && cb.value) { picked[cb.value] = true; count++; }
    });
    if (!count) { toast('请至少勾选一只计划', 'err'); return; }
    var sched = readSchedule('bpl');
    if (!sched) return;
    var amount = Number($('#bpl_amount') ? $('#bpl_amount').value : '');
    if (!isFinite(amount) || amount < 1) { toast('请填写不少于 1 元的每期定投金额', 'err'); return; }
    if (amount > 10000000) { toast('每期定投金额过大（上限 1000 万元）', 'err'); return; }
    amount = Math.round(amount * 100) / 100;
    var startDate = planStartDate();
    var nextPlans = (S.state.plans || []).map(function (p) {
      if (!picked[p.id] || p.exec_mode === 'legacy' || p.custom_configured) return p;
      return Object.assign({}, p, {
        exec_mode: 'custom', custom_freq: sched.freq, custom_weekday: sched.weekday,
        custom_monthday: sched.monthday, custom_amount: amount,
        start_asof: startDate || p.start_asof || ''
      });
    });
    var j = await persist({ plans: nextPlans });
    if (j) closeModal();
  }

  function openRecommendedPlanSetup() {
    var cands = recommendedPlanCandidates();
    if (!cands.length) { toast('当前没有可一键设置的推荐买入指数（已设置好的计划不会覆盖）', 'ok'); return; }
    UI.modal = { type: 'rec-plan' };
    var rows = cands.map(function (c) {
      var key = [c.plan_id || '', c.holding_id, c.code].join('|');
      return '<div class="batch-item"><input type="checkbox" class="rec-pick" value="' + esc(key) + '" checked>'
        + '<span style="flex:1;min-width:0"><b>' + esc(c.fund_name) + '</b><small>推荐 ¥' + fmtMoney(c.amount, 0)
        + ' · ' + (c.k || 0) + ' 份 · p ' + (c.p != null ? Number(c.p).toFixed(1) : '—') + ' · ' + esc(c.index_name || c.code) + '</small></span>'
        + '<span class="rec-amt">¥<input class="rec-amount" type="number" min="1" step="1" value="' + esc(c.amount) + '" aria-label="' + esc(c.fund_name) + '参考金额改每期金额"></span></div>';
    }).join('');
    openModal([
      '<h3>按推荐一键设定投</h3>',
      '<p class="form-hint">下面 ' + cands.length + ' 只指数是本周推荐买入、且还没有设置好定投的（已有设置的计划不会列入，也不会被覆盖）。勾选要设置的，每只金额已预填本周推荐买入金额，可逐只修改；统一选一个周期后保存。</p>',
      '<div class="batch-list" id="recPlanList">' + rows + '</div>',
      scheduleFieldsHtml('rec', 'weekly', 5, 1),
      '<p class="form-hint">保存后会新建计划，或把已有的待设置计划补上周期和金额；从今天之后的第一个定投日开始自动检查，今天不追溯（当前日期 ' + esc(planStartDate()) + '）。主动权益基金没有推荐估值，可在「持仓」里点对应基金旁的「设计划」单独设置。</p>',
      '<div class="form-actions"><button type="button" class="btn primary" data-action="rec-plan-save">按推荐保存并应用</button><button type="button" class="btn ghost" data-action="modal-close">取消</button></div>'
    ].join(''));
    bindScheduleFields('rec');
  }

  async function saveRecommendedPlanFromModal() {
    var picked = [];
    var items = document.querySelectorAll('#recPlanList .batch-item');
    items.forEach(function (item) {
      var cb = item.querySelector('.rec-pick');
      if (!cb || !cb.checked) return;
      var parts = String(cb.value || '').split('|');
      if (parts.length < 3) return;
      var amtInput = item.querySelector('.rec-amount');
      var amount = Number(amtInput ? amtInput.value : '');
      if (!isFinite(amount) || amount < 1) { picked.push({ bad: true }); return; }
      if (amount > 10000000) { picked.push({ bad: true }); return; }
      picked.push({
        plan_id: parts[0] || null, holding_id: parts[1], code: parts[2],
        amount: Math.round(amount * 100) / 100,
      });
    });
    if (!picked.length) { toast('请至少勾选一只推荐买入的指数', 'err'); return; }
    if (picked.some(function (x) { return x.bad; })) { toast('每期定投金额需为不少于 1 元、且不超过 1000 万元的数字', 'err'); return; }
    var sched = readSchedule('rec');
    if (!sched) return;
    var nextPlans = (S.state.plans || []).slice();
    var nextHoldings = (S.state.holdings || []).slice();
    var startDate = planStartDate();
    var changed = 0;
    picked.forEach(function (x) {
      if (x.plan_id) {
        var pos = nextPlans.findIndex(function (p) { return p.id === x.plan_id; });
        if (pos < 0) return;
        var old = nextPlans[pos];
        if (!old.active || (old.exec_mode !== 'legacy' && old.custom_configured)) return;
        nextPlans[pos] = Object.assign({}, old, {
          exec_mode: 'custom', custom_freq: sched.freq, custom_weekday: sched.weekday,
          custom_monthday: sched.monthday, custom_amount: x.amount,
          start_asof: startDate || old.start_asof || ''
        });
        changed++;
        return;
      }
      var h = nextHoldings.find(function (y) { return y.id === x.holding_id; });
      if (!h || h.bucket !== 'ammo_index') return;
      if (nextPlans.some(function (p) { return p.active && p.index_code === x.code; })) return;
      nextPlans.push({
        id: newId('p'), holding_id: h.id, index_code: x.code, source: 'external',
        ammo_holding_id: null, active: true, created_at: new Date().toISOString(),
        start_asof: startDate, note: '', exec_mode: 'custom', custom_freq: sched.freq,
        custom_weekday: sched.weekday, custom_monthday: sched.monthday, custom_amount: x.amount
      });
      changed++;
    });
    if (!changed) { toast('没有可保存的计划（可能已设置过或被暂停）', 'err'); return; }
    var j = await persist({ plans: nextPlans });
    if (j) {
      closeModal();
      toast('已按推荐设置 ' + changed + ' 只定投计划，可在计划列表逐只修改', 'ok');
    }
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

  // ------------------------------------------------------------------ 高估卖出 / 撤销 / 设置 / 备份
  async function confirmSell(indexCode) {
    var s = ((S.view && S.view.signals) || []).find(function (x) { return x.index_code === indexCode; });
    if (!s) return;
    var msg = '记录本周高估卖出：' + s.index_name + '\n第 ' + s.week_no + '/6 周，参考卖出 ¥' + fmtMoney(s.slice) + '（基数 S=¥' + fmtMoney(s.basis) + '，按当前持仓比例卖出，回款记入你的弹药·债券基金；若还没有弹药·债券基金持仓需先添加）。\n\n确认已按实际成交执行？';
    if (!window.confirm(msg)) return;
    var j = await api('/api/sell_confirm', { method: 'POST', body: { index_code: indexCode } });
    applyResp(j);
    render();
    if (j.events && j.events.length) toast(j.events[j.events.length - 1], 'ok');
  }

  async function undoTrade(tradeId) {
    var t = ((S.state && S.state.trades) || []).find(function (x) { return x.id === tradeId; });
    if (!t) return;
    if (!window.confirm('撤销这笔交易？\n' + (t.description || '') + '\n金额 ¥' + fmtMoney(t.amount) + '\n持仓份额与弹药扣款（或卖出回款）将反向恢复。')) return;
    var j = await api('/api/trade_undo', { method: 'POST', body: { trade_id: tradeId } });
    applyResp(j);
    render();
    if (j.events && j.events.length) toast(j.events[j.events.length - 1], 'ok');
  }

  async function saveSettings() {
    if (sq40Mode()) return;  // SQ40 为只读口径（A0 自动取总资产），无需保存设置
    var a0El = $('#setA0'), uEl = $('#setU'), autoEl = $('#setA0Auto');
    var auto = !(autoEl && !autoEl.checked);
    var a0 = auto ? parseNum(S.view && S.view.unit ? S.view.unit.a0 : '') : parseNum(a0El ? a0El.value : '');
    var ovRaw = uEl ? (uEl.value || '').trim() : '';
    var ov = ovRaw === '' ? null : parseNum(ovRaw);
    if (a0 == null) a0 = 0;
    if (!auto && a0 < 0) { toast('固定 A0 需为 ≥0 的数字', 'err'); return; }
    if (ovRaw !== '' && (ov == null || ov <= 0)) { toast('自定义 U 需为 >0 的数字，或留空', 'err'); return; }
    var next = Object.assign({}, S.state.settings, {
      dca_mode: 'classic', a0_mode: auto ? 'auto' : 'fixed', initial_asset: a0, unit_override: ov
    });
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
    'switch-tab': function (btn) {
      var hadEdit = !!UI.quickEditId;
      UI.quickEditId = null;
      UI.tab = normalizeTab(btn.dataset.tab || 'week');
      if (hadEdit) renderHoldings();
      applyTab(true);
    },
    'modal-close': function () { closeModal(); },
    'open-add-holding': function () { openHoldingModal(null, {}); },
    'holding-edit': function (btn) { openHoldingModal(btn.dataset.id, null); },
    'holding-quick-edit': function (btn) {
      var id = btn.dataset.id;
      UI.quickEditId = (UI.quickEditId === id) ? null : id;
      if (UI.tab !== 'holdings') { UI.tab = 'holdings'; applyTab(true); return; }
      renderHoldings();
      if (UI.quickEditId) {
        var input = $('#quickHoldingInput');
        if (input) { try { input.focus(); input.select(); } catch (_) {} }
      }
    },
    'holding-plan': function (btn) {
      var id = btn.dataset.id;
      var active = ((S.state && S.state.plans) || []).find(function (p) {
        return p.holding_id === id && p.active;
      });
      if (active) openPlanModal(null, { editPlanId: active.id });
      else openPlanModal(id, {});
    },
    'holding-quick-save': async function () { await saveQuickHolding(); },
    'holding-quick-cancel': function () { UI.quickEditId = null; renderHoldings(); },
    'holding-delete': async function (btn) { await deleteHolding(btn.dataset.id); },
    'holding-save': async function (btn) { await withBusy(btn, saveHoldingFromModal); },
    'lookup-fund': async function (btn) { await withBusy(btn, lookupForModal); },
    'open-plan-modal': function () { openPlanModal(null, {}); },
    'open-recommended-plan-setup': function () { openRecommendedPlanSetup(); },
    'rec-plan-save': async function (btn) { await withBusy(btn, saveRecommendedPlanFromModal); },
    'open-batch-plan-setup': function () { openBatchPlanSetup(); },
    'batch-plan-save': async function (btn) { await withBusy(btn, saveBatchPlanFromModal); },
    'plan-save': async function (btn) { await withBusy(btn, savePlanFromModal); },
    'plan-edit': function (btn) { openPlanModal(null, { editPlanId: btn.dataset.id }); },
    'plan-toggle': async function (btn) { await togglePlan(btn.dataset.id); },
    'plan-delete': async function (btn) { await deletePlan(btn.dataset.id); },
    'sell-confirm': async function (btn) { await withBusy(btn, function () { return confirmSell(btn.dataset.index); }); },
    'trade-undo': async function (btn) { await withBusy(btn, function () { return undoTrade(btn.dataset.id); }); },
    'quarter-done': async function () {
      var q = S.view && S.view.quarter;
      if (!q || !q.quarter) return;
      if (!window.confirm('本季不再提醒 ' + q.quarter + ' 季度再平衡？\n（只是关闭/重新打开提醒；不会自动调仓，后续请按参考调仓并修改持仓）')) return;
      await persist({ settings: Object.assign({}, S.state.settings, { quarter_done: q.quarter }) });
    },
    'quarter-reopen': async function () {
      await persist({ settings: Object.assign({}, S.state.settings, { quarter_done: '' }) });
    },
    'save-settings': async function (btn) { await withBusy(btn, saveSettings); },
    'sync': async function (btn) { await withBusy(btn, function () { return sync(false); }); },
    'force-nav': async function (btn) { await withBusy(btn, function () { return sync(true); }); },
    'export-backup': async function (btn) { await withBusy(btn, exportBackup); },
    'import-backup': function () { var f = $('#fileImport'); if (f) f.click(); },
    'val-filter': function (btn) { UI.valFilter = btn.dataset.filter || 'all'; UI.valShowAll = false; renderRecs(); },
    'val-show-all': function () { UI.valShowAll = !UI.valShowAll; renderRecs(); },
    'goto-a0': function () {
      UI.quickEditId = null;
      UI.tab = 'more';
      applyTab(true);
      setTimeout(function () {
        var el = $('#setA0Auto') || $('#setA0');
        if (el) { el.focus(); try { el.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (_) {} }
      }, 30);
    },
    'goto-holdings': function () {
      UI.quickEditId = null;
      UI.tab = 'holdings';
      applyTab(true);
    },
    'goto-plans': function () {
      UI.quickEditId = null;
      UI.tab = 'more';
      applyTab(true);
      setTimeout(function () {
        var el = $('#secPlans');
        if (el && el.scrollIntoView) { try { el.scrollIntoView({ block: 'start', behavior: 'smooth' }); } catch (_) {} }
      }, 30);
    },
    'identify-unbound': async function (btn) { await withBusy(btn, identifyUnbound); },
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
      if (t.id === 'hf_bucket') { updateHoldingModalFields(); return; }
      if (t.id === 'pl_source') { updatePlanModalFields(); return; }
      if (t.id === 'setA0Auto') {
        var row = $('#a0FixedRow'), a0El = $('#setA0');
        if (row) row.style.display = t.checked ? 'none' : '';
        if (a0El && !t.checked && !String(a0El.value || '').trim()) {
          a0El.value = (S.view && S.view.unit && S.view.unit.a0) || '';
        }
        UI.settingsDirty = true;
        return;
      }
      if (t.id === 'fileImport') { importBackup(t.files && t.files[0]); t.value = ''; return; }
      if (t.id === 'valType') { UI.valType = t.value || 'all'; UI.valShowAll = false; renderRecs(); return; }
    });

    document.addEventListener('input', function (e) {
      var t = e.target;
      if (!t) return;
      if (t.closest && t.closest('#secSettings')) { UI.settingsDirty = true; }
      if (t.id === 'valSearch') {
        UI.valQuery = t.value || '';
        UI.valShowAll = false;
        var caret = t.selectionStart;
        renderRecs();
        var el = $('#valSearch');
        if (el) {
          el.focus();
          try { el.setSelectionRange(caret, caret); } catch (_) {}
        }
        return;
      }
      if (t.id === 'hf_code' && UI.modal && UI.modal.type === 'holding' && UI.modal.kind === 'fund') {
        var c = (t.value || '').trim();
        if (/^\d{6}$/.test(c) && (!UI.modal.lookup || UI.modal.lookup.code !== c)) lookupForModal();
      }
    });

    $('#modal').addEventListener('click', function (e) {
      if (e.target === $('#modal')) closeModal();
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && !$('#modal').classList.contains('hidden')) closeModal();
      if (e.key === 'Escape' && UI.quickEditId) { UI.quickEditId = null; renderHoldings(); }
      if (e.key === 'Enter' && e.target && e.target.id === 'quickHoldingInput') {
        e.preventDefault();
        saveQuickHolding().catch(function (err) { toast('保存失败：' + (err && err.message ? err.message : err), 'err'); });
      }
    });

    $('#btnSync').addEventListener('click', function () { withBusy(this, function () { return sync(false); }); });
  }

  // ------------------------------------------------------------------ 渲染入口
  function render() {
    if (!S.view) return;
    renderHeader();
    renderBanner();
    renderOverview();
    renderWeekPlans();
    renderSignals();
    renderWeekHoldings();
    renderPlans();
    renderHoldings();
    renderRecs();
    renderTrades();
    if (!UI.settingsDirty) renderSettings();
    renderFooter();
    applyTab(false);
  }

  function renderFatal(message) {
    $('#hdrSub').textContent = '尚未连接';
    var b = $('#banner');
    if (b) { b.classList.remove('hidden'); b.innerHTML = '<div class="alert"><span class="alert-ico">!</span><div class="alert-body"><b>无法连接本地模块</b><ul><li>' + esc(message) + '</li><li>请在仓库根目录运行：<code>.venv\\Scripts\\python.exe scripts\\portfolio_module.py</code>，然后刷新本页。</li></ul></div></div>'; }
    $('#main').innerHTML = '<section class="pane active"><div class="card"><div class="empty">本地模块没有响应。确认服务已启动后刷新页面。</div></div></section>';
    $('#footer').textContent = '';
  }

  async function boot() {
    var h = normalizeTab((location.hash || '').replace(/^#/, ''));
    if (TABS.indexOf(h) >= 0) UI.tab = h;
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
