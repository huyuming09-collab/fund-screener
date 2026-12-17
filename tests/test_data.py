# -*- coding: utf-8 -*-
"""data.py 纯函数（F10/经理页解析）单测——全部离线，不触发任何抓取。"""
from fundscorer import data as D

# fundf10/jjjl_*.html 的"现任基金经理简介"区结构（2026-10-19 实抓样本裁剪）：
# 每位现任经理一个 jl_intro 块：经理链接 + 姓名 + 上任日期。
JJJL_TWO = '''
<div class="boxitem w790"><h4 class="t"><label class="left">现任基金经理简介</label></h4>
<div class="jl_intro"><a href="//fund.eastmoney.com/manager/30506386.html"><img src="a.jpg"/></a><div class="text">
<p><strong>姓名：</strong><a style='color:#333;' href="//fund.eastmoney.com/manager/30506386.html">张城源</a></p>
<p><strong>上任日期：</strong>2016-12-26</p><p>简介文本……</p></div></div>
<div class="jl_intro"><a href="//fund.eastmoney.com/manager/30199875.html"><img src="b.jpg"/></a><div class="text">
<p><strong>姓名：</strong><a style='color:#333;' href="//fund.eastmoney.com/manager/30199875.html">毛颖</a></p>
<p><strong>上任日期：</strong>2017-01-18</p></div></div>
</div>'''

JJJL_ONE_NO_START = '''
<div class="jl_intro"><a href="//fund.eastmoney.com/manager/30131213.html"><img src="c.jpg"/></a><div class="text">
<p><strong>姓名：</strong><a href="//fund.eastmoney.com/manager/30131213.html">王晓晨</a></p>
<p>（无上任日期字段）</p></div></div>'''


def test_parse_jjl_intro_two_managers():
    """共管基金：每位现任经理一条，姓名/ID/上任日期成对（此前只记第一位）。"""
    out = D._parse_jjl_intro(JJJL_TWO)
    assert [x["name"] for x in out] == ["张城源", "毛颖"]
    assert out[0]["id"] == "30506386" and out[0]["start"] == "2016-12-26"
    assert out[1]["id"] == "30199875" and out[1]["start"] == "2017-01-18"


def test_parse_jjl_intro_single_without_start():
    out = D._parse_jjl_intro(JJJL_ONE_NO_START)
    assert len(out) == 1
    assert out[0]["name"] == "王晓晨" and out[0]["id"] == "30131213"
    assert out[0]["start"] == ""            # 字段缺失 → 空串（下游 tenure=None）


def test_parse_jjl_intro_empty_and_broken():
    assert D._parse_jjl_intro("") == []
    # 无经理链接的块跳过；缺姓名的块跳过（数据不足不猜测）
    broken = ('<div class="jl_intro">无链接块</div>'
              '<div class="jl_intro"><a href="//fund.eastmoney.com/manager/1.html">x</a>'
              '<p><strong>上任日期：</strong>2020-01-01</p></div>')
    assert D._parse_jjl_intro(broken) == []


def test_is_bond_like(monkeypatch):
    # v5.6 经理产品口径（2026-10-20 拍板）：权益产品不参与经理全产品年化中位数
    monkeypatch.setattr(D, "_fund_types", lambda: {
        "001257": "债券型-混合二级", "110007": "混合型-偏债",
        "161725": "混合型-偏股", "001186": "股票型-普通股票"})
    assert D._is_bond_like("001257", "兴业收益增强债券")
    assert D._is_bond_like("110007", "易方达稳健收益混合")
    assert not D._is_bond_like("161725", "某某成长混合")
    assert not D._is_bond_like("001186", "某某股票精选")
    # 类型表未覆盖（含已离任/清盘的历史产品）→ 名称含"债"兜底，不猜测
    assert D._is_bond_like("999991", "某增强回报债券")
    assert not D._is_bond_like("999992", "某均衡配置混合")


def test_manager_career_ann_excludes_bonds(monkeypatch):
    """2026-11-18 剔债口径（张清华案例，用户定模块定位）：
    债券/偏债产品不进复合——权益能力只看权益产品；缓存键 v3（v2=含债口径作废）。"""
    import pandas as pd
    spans = [
        dict(code="999991", name="某增强回报债券",
             start=pd.Timestamp("2020-01-01"), end=None),
        dict(code="999992", name="某某均衡配置混合",
             start=pd.Timestamp("2020-01-01"), end=None),
    ]
    monkeypatch.setattr(D, "_fund_types", lambda: {})      # 类型表不覆盖 → 名称兜底
    monkeypatch.setattr(D, "_manager_products_spans",
                        lambda mid, refresh=False: spans)
    monkeypatch.setattr(D, "_load_cache", lambda key, ttl: None)

    def fake_nav(code):
        n = 500
        idx = pd.date_range("2020-01-01", periods=n, freq="B")
        r = 0.0 if code == "999991" else 0.0004      # 债券0% / 权益≈+10.5%年化
        return pd.DataFrame({"date": idx, "nav": (1 + r) ** pd.Series(range(n)).values})

    monkeypatch.setattr(D, "fetch_nav", fake_nav)
    saved = []
    monkeypatch.setattr(D, "_save_cache", lambda key, info: saved.append((key, info)))
    v = D.manager_career_ann("12345")
    # 剔债 → ≈权益自身年化(~10.5%)；若含债会被0%产品摊到~5%（11-17 含债口径）
    assert v is not None and v > 0.09, v
    assert saved and saved[0][0].startswith("mgrann_v3_"), saved
    # 全是债产品 → 剔完无产品 → None（非双十/不显示）
    monkeypatch.setattr(D, "_manager_products_spans",
                        lambda mid, refresh=False: spans[:1])
    assert D.manager_career_ann("12345") is None


def test_fetch_f10_reads_and_writes_same_v3_key(monkeypatch):
    """回归（2026-10-20 评审处置中发现）：fetch_f10 读端曾留在 v2、写端已在 v3——
    旧 v2 缓存 7 天内直接命中 → 永不重抓、managers 永远解析不出来，
    v5.5 共管与 v5.7 团队系数全失效。读写必须同键。"""
    loaded, saved = [], []
    monkeypatch.setattr(D, "_load_cache",
                        lambda key, ttl: (loaded.append(key), None)[1])
    monkeypatch.setattr(D, "_save_cache",
                        lambda key, info: saved.append(key))
    monkeypatch.setattr(D, "_http", lambda *a, **k: "<th>基金简称</th><td>测试债券A</td>")
    D.fetch_f10("000001")
    assert loaded == ["f10_v3_000001"]
    assert saved == ["f10_v3_000001"]


class TestPurchaseStatus:
    """申购状态（2026-10-20 用户要求：暂停申购在卡片标注）。"""

    HTML_LIM = ('<span>交易状态：</span><span class="staticCell">限大额  '
                '(<span>单日累计购买上限5000.00万元</span>)</span>')
    HTML_SUS = '<span>交易状态：</span><span class="staticCell">暂停申购</span>'

    def test_parse_sgzt(self):
        assert D._parse_sgzt(self.HTML_LIM) == "限大额"
        assert D._parse_sgzt(self.HTML_SUS) == "暂停申购"
        assert D._parse_sgzt("<html>没有状态字段</html>") is None

    def test_sgzt_suspended(self):
        assert D.sgzt_suspended("暂停申购") is True
        assert D.sgzt_suspended("暂停交易") is True
        assert D.sgzt_suspended("封闭期") is True
        assert D.sgzt_suspended("未开放") is True
        assert D.sgzt_suspended("限大额") is False   # 限大额仍可小额申购，不标"不能申购"
        assert D.sgzt_suspended("开放申购") is False
        assert D.sgzt_suspended(None) is False

    def test_fetch_readonly_skips_network(self, monkeypatch):
        # --skip-refresh 语义：只读缓存，缓存缺失也不联网
        monkeypatch.setattr(D, "_load_cache", lambda key, h: None)

        def boom(*a, **k):
            raise AssertionError("readonly 模式不得联网")
        monkeypatch.setattr(D, "_http", boom)
        assert D.fetch_purchase_status(["000001"], refresh=False) == {}

    def test_fetch_refresh_cache_hit_and_new(self, monkeypatch):
        saved = {}
        monkeypatch.setattr(D, "_load_cache",
                            lambda key, h: "开放申购" if key == "sgzt_v1_000002" else None)
        monkeypatch.setattr(D, "_save_cache", lambda key, obj: saved.update({key: obj}))
        monkeypatch.setattr(D, "_http", lambda *a, **k: self.HTML_SUS)
        out = D.fetch_purchase_status(["000001", "000002"], refresh=True, sleep_s=0)
        assert out == {"000001": "暂停申购", "000002": "开放申购"}
        assert saved == {"sgzt_v1_000001": "暂停申购"}


# ---- 2026-10-21 经理任期口径修复（用户发现某长债 top1 经理实际任期<2年却过了 S3 闸；
# 当日二改：用户校正"共管期也算真实任期"——任职记录表每行可含多位共管经理，口径 =
# 连续在任（含共管期），与经理侧历任表一致）----
# 任职记录表实抓样本裁剪自 006212（注意 2025-03-05~2025-12-16 行内两人共管）：
JJJL_TABLE_006212 = '''
<table class="w790"><tbody>
<tr><td>2025-12-17</td><td>至今</td><td><a href='http://fund.eastmoney.com/manager/30437326.html'>吴萍萍</a> </td><td>308天</td></tr>
<tr><td>2025-03-05</td><td>2025-12-16</td><td><a href='http://fund.eastmoney.com/manager/30500700.html'>刘长俊</a> <a href='http://fund.eastmoney.com/manager/30437326.html'>吴萍萍</a> </td><td>286天</td></tr>
<tr><td>2023-10-25</td><td>2025-03-04</td><td><a href='http://fund.eastmoney.com/manager/30500700.html'>刘长俊</a> </td><td>1年又131天</td></tr>
<tr><td>2021-01-28</td><td>2023-10-24</td><td><a href='http://fund.eastmoney.com/manager/30698282.html'>车日楠</a> </td><td>2年又269天</td></tr>
<tr><td>2020-04-30</td><td>2021-01-27</td><td><a href='http://fund.eastmoney.com/manager/30437326.html'>吴萍萍</a> <a href='http://fund.eastmoney.com/manager/30698282.html'>车日楠</a> </td><td>272天</td></tr>
<tr><td>2019-04-30</td><td>2020-04-29</td><td><a href='http://fund.eastmoney.com/manager/30437326.html'>吴萍萍</a> </td><td>1年又0天</td></tr>
<tr><td>2018-08-24</td><td>2019-02-28</td><td><a href='http://fund.eastmoney.com/manager/30437326.html'>吴萍萍</a> </td><td>188天</td></tr>
</tbody></table>'''

JJJL_INTRO_STALE = '''
<div class="jl_intro"><a href="//fund.eastmoney.com/manager/30437326.html"><img src="a.jpg"/></a><div class="text">
<p><strong>姓名：</strong><a style='color:#333;' href="//fund.eastmoney.com/manager/30437326.html">吴萍萍</a></p>
<p><strong>上任日期：</strong>2018-08-24</p></div></div>'''


class TestMgrTenureContinuousRun:
    """经理任本基金口径 = **连续在任（含共管期）**（2026-10-21 二改，用户校正）。

    - jl_intro 简介日期是首次上任日，回归接管时不更新 → 不作数（虚增）；
    - 任职表"至今"行起始只覆盖独任期 → 漏共管期（少算）；
    - 正确 = 表内全部区间按经理合并，与"至今"段无缝相接（间隔 ≤7 天）的往期并入。
    例：006212 东方臻选 吴萍萍 = 2018-08~2021-01 离任 + 2025-03 增聘共管 +
    2025-12 转独任 → 真实任期 2025-03-05 起 ≈1.63 年（经理侧历任表同口径）。
    """

    def test_parse_multi_manager_rows(self):
        st = D._parse_manager_stints(JJJL_TABLE_006212)
        # 共管行同时记入两位经理
        assert ["2025-03-05", "2025-12-16"] in st["30437326"]
        assert ["2025-03-05", "2025-12-16"] in st["30500700"]
        assert ["2025-12-17", ""] in st["30437326"]   # "" = 至今（表格自上而下倒序）

    def test_continuous_run_includes_co_mgmt(self):
        st = D._parse_manager_stints(JJJL_TABLE_006212)
        # 吴萍萍：共管段无缝并入 → 2025-03-05（非"至今"行 2025-12-17，更非简介 2018）
        assert D._current_run_start(st["30437326"]) == "2025-03-05"

    def test_old_stint_with_gap_not_merged(self):
        st = D._parse_manager_stints(JJJL_TABLE_006212)
        # 刘长俊：无"至今"行 → 非现任
        assert D._current_run_start(st["30500700"]) is None

    def test_reconcile_overrides_stale_intro(self):
        info = {"manager_id": "30437326", "manager_start": "2025-12-17",
                "managers": [{"name": "吴萍萍", "id": "30437326", "start": "2018-08-24"}],
                "current_stints": {"30437326": "2025-03-05"}}
        assert D._reconcile_mgr_starts(info)["managers"][0]["start"] == "2025-03-05"

    def test_reconcile_fallback_primary_only(self):
        # 旧缓存无 current_stints：回退 主经理 ↔ 独任期起点（保守，可能少共管期）
        info = {"manager_id": "9", "manager_start": "2025-12-17",
                "managers": [{"name": "甲", "id": "9", "start": "2018-08-24"}]}
        assert D._reconcile_mgr_starts(info)["managers"][0]["start"] == "2025-12-17"

    def test_reconcile_noop_without_managers(self):
        info = {"manager_id": "1", "manager_start": "2024-01-01"}
        assert D._reconcile_mgr_starts(info) == info


# ---------------------------------------------------------------- v5.22 指数估值建库
class TestFetchF10Options:
    """指数估值建库用 with_manager=False 省掉 jjjl 页（且不得污染债券池读端）。"""

    JBGK = ('<table><tr><th>基金简称</th><td>测试指数A</td></tr>'
            '<tr><th>基金类型</th><td>指数型-股票</td></tr>'
            '<tr><th>成立日期/规模</th><td>2019年01月01日</td></tr>'
            '<tr><th>净资产规模</th><td>12.34亿元</td></tr>'
            '<tr><th>管理费率</th><td>0.50%</td></tr>'
            '<tr><th>托管费率</th><td>0.10%</td></tr>'
            '<tr><th>销售服务费率</th><td>0.00%</td></tr>'
            '<tr><th>业绩比较基准</th><td>沪深300指数收益率*95%+银行活期存款利率(税后)*5%</td></tr>'
            '<tr><th>基金经理人</th><td><a>张三</a></td></tr></table>')

    def test_skip_manager_avoids_jjjl_request(self, monkeypatch):
        calls, saved = [], {}
        monkeypatch.setattr(D, "_load_cache", lambda key, hours: None)
        monkeypatch.setattr(D, "_save_cache", lambda key, obj: saved.update({key: obj}))

        def fake_http(url, encoding="gbk", referer=None):
            calls.append(url)
            return self.JBGK

        monkeypatch.setattr(D, "_http", fake_http)
        info = D.fetch_f10("999001", with_manager=False)
        assert info["benchmark"].startswith("沪深300指数")
        assert "managers" not in info
        assert len(calls) == 1 and "/jbgk_" in calls[0]
        assert "f10_v3_999001" in saved

    def test_manager_request_refetches_managerless_cache(self, monkeypatch):
        calls = []
        monkeypatch.setattr(D, "_load_cache",
                            lambda key, hours: {"code": "999002", "benchmark": "x"})
        monkeypatch.setattr(D, "_save_cache", lambda key, obj: None)

        def fake_http(url, encoding="gbk", referer=None):
            calls.append(url)
            return self.JBGK

        monkeypatch.setattr(D, "_http", fake_http)
        info = D.fetch_f10("999002", with_manager=True)
        assert "/jjjl_999002" in "".join(calls)      # 缓存缺 managers → 重抓
        assert "managers" in info

    def test_managerless_cache_served_when_not_needed(self, monkeypatch):
        calls = []
        monkeypatch.setattr(D, "_load_cache",
                            lambda key, hours: {"code": "999003", "benchmark": "x"})
        monkeypatch.setattr(D, "_http", lambda *a, **k: calls.append(1) or "")
        info = D.fetch_f10("999003", with_manager=False)
        assert info["benchmark"] == "x" and not calls


# ---------------------------------------------------------------- market 抓取开关
class TestMarketRefreshFlag:
    """2026-11-15 修复：--skip-refresh 时市场段只用现有缓存（含过期），不联网。
    背景：原24h TTL+PE段强制刷新 → asof 不变数值漂移（59.9→63.8），违反 AGENTS §8。"""

    def test_ttl_contract(self):
        from fundscorer import market as MK
        MK._REFRESH[0] = True
        assert MK._ttl() == 24
        MK._REFRESH[0] = False
        try:
            assert MK._ttl() == 87600                      # 10年=形同不过期
        finally:
            MK._REFRESH[0] = True

    def test_fetch_passes_stretched_ttl_without_refresh(self, monkeypatch):
        """refresh=False → 抓取函数按超长 TTL 查缓存（命中即不联网）。"""
        from fundscorer import market as MK
        calls = []
        MK._REFRESH[0] = False
        monkeypatch.setattr(MK.D, "_load_cache",
                            lambda k, h: (calls.append(h), "STALE")[1])
        try:
            out = MK._fetch_bond10()
        finally:
            MK._REFRESH[0] = True
        assert out == "STALE"
        assert calls == [87600]


class TestOptionImpliedVol:
    """2026-12-16：iVIX 源停更，改用上交所官方期权风险指标算近月 ATM IV。"""

    def test_atm_nearest_expiry_median(self):
        import pandas as pd
        from fundscorer import market as MK
        df = pd.DataFrame([
            {"CONTRACT_SYMBOL": "50ETF购12月2850", "DELTA_VALUE": 0.50,
             "IMPLC_VOLATLTY": 0.15},
            {"CONTRACT_SYMBOL": "50ETF沽12月2850", "DELTA_VALUE": -0.50,
             "IMPLC_VOLATLTY": 0.17},
            {"CONTRACT_SYMBOL": "50ETF购3月2850", "DELTA_VALUE": 0.50,
             "IMPLC_VOLATLTY": 0.30},
            {"CONTRACT_SYMBOL": "300ETF购12月2850", "DELTA_VALUE": 0.50,
             "IMPLC_VOLATLTY": 0.99},
        ])
        # 只取最近到期月(12月)、50ETF、ATM 两腿中位数 → 16.0%
        assert abs(MK._atm_iv_from_risk(df, "20261211") - 16.0) < 1e-6

    def test_atm_month_wrap_and_wide_delta_fallback(self):
        import pandas as pd
        from fundscorer import market as MK
        df = pd.DataFrame([
            {"CONTRACT_SYMBOL": "50ETF购1月2800", "DELTA_VALUE": 0.80,
             "IMPLC_VOLATLTY": 0.20},
            {"CONTRACT_SYMBOL": "50ETF购3月2800", "DELTA_VALUE": 0.80,
             "IMPLC_VOLATLTY": 0.40},
        ])
        # 12月底 → 1月是最近月；无 0.35~0.65 时放宽到 0.2~0.8
        assert abs(MK._atm_iv_from_risk(df, "20261225") - 20.0) < 1e-6

    def test_official_fetch_series(self, monkeypatch):
        import pandas as pd
        import akshare as ak
        from fundscorer import market as MK
        monkeypatch.setattr(ak, "option_risk_indicator_sse",
                            lambda **kw: pd.DataFrame([{"CONTRACT_SYMBOL": "x"}]))
        monkeypatch.setattr(MK, "_atm_iv_from_risk",
                            lambda df, date: 14.0 if date == "20261210" else 15.0)
        out = MK._fetch_ivix_official("20261210", "20261211")
        assert list(out.index.strftime("%Y%m%d")) == ["20261210", "20261211"]
        assert list(out.values) == [14.0, 15.0]

    def test_prefers_official_history_over_qvix(self, monkeypatch):
        import pandas as pd
        import akshare as ak
        from fundscorer import market as MK
        official = pd.Series([12.0, 13.0],
                             index=pd.to_datetime(["2026-12-10", "2026-12-11"]))
        calls = []

        def fake_load(key, hours):
            calls.append((key, hours))
            if key == "ivix" and hours == 24:
                return None
            if key == "atm_iv_hist":
                return official
            return None

        def fail_qvix():
            raise AssertionError("官方历史存在时不应再抓 QVIX")

        monkeypatch.setattr(MK.D, "_load_cache", fake_load)
        monkeypatch.setattr(MK.D, "_save_cache",
                            lambda key, val: calls.append(("save", key)))
        monkeypatch.setattr(MK, "_fetch_ivix_official",
                            lambda start, end: pd.Series(dtype=float))
        monkeypatch.setattr(ak, "index_option_50etf_qvix", fail_qvix)
        out = MK._fetch_ivix()
        assert abs(out.iloc[-1] - 13.0) < 1e-9
        assert ("save", "ivix") in calls
        assert ("save", "atm_iv_hist") in calls


class TestMarketMarginSupplement:
    """2026-12-16：两融历史源停更，用交易所官方接口补齐最新交易日。"""

    def test_append_official_after_stale_source(self, monkeypatch):
        import pandas as pd
        import akshare as ak
        from fundscorer import market as MK
        base = pd.Series([1.0e12, 1.1e12],
                         index=pd.to_datetime(["2026-11-04", "2026-11-05"]))
        monkeypatch.setattr(
            ak, "stock_margin_sse",
            lambda **kw: pd.DataFrame({"信用交易日期": ["2026-11-06"],
                                       "融资融券余额": [1.2e12]}))
        monkeypatch.setattr(
            ak, "stock_margin_szse",
            lambda date: pd.DataFrame({"融资融券余额": [8000.0]}))  # 亿元
        out = MK._append_margin_official(base)
        assert out.index.max() == pd.Timestamp("2026-11-06")
        assert abs(out.iloc[-1] - 2.0e12) < 1.0

    def test_official_source_failure_keeps_history(self, monkeypatch):
        import pandas as pd
        import akshare as ak
        from fundscorer import market as MK
        base = pd.Series([1.1e12], index=pd.to_datetime(["2026-11-05"]))

        def boom(**kw):
            raise RuntimeError("network down")
        monkeypatch.setattr(ak, "stock_margin_sse", boom)
        out = MK._append_margin_official(base)
        assert out is base


class TestMarketRobustness:
    """2026-12-17：月度新发基金去半截月、指标 data_date、单指标旧缓存兜底。"""

    def test_drop_incomplete_month(self):
        import pandas as pd
        from fundscorer import market as MK
        s = pd.Series([1.0, 2.0, 0.5],
                      index=pd.to_datetime(["2026-10-01", "2026-11-01", "2026-12-01"]))
        out = MK._drop_incomplete_month(s, today="2026-12-17")
        assert list(out.index.strftime("%Y-%m")) == ["2026-10", "2026-11"]

    def test_drop_incomplete_month_keeps_complete_series(self):
        import pandas as pd
        from fundscorer import market as MK
        s = pd.Series([1.0, 2.0], index=pd.to_datetime(["2026-10-01", "2026-11-01"]))
        out = MK._drop_incomplete_month(s, today="2026-12-17")
        assert list(out.index.strftime("%Y-%m")) == ["2026-10", "2026-11"]

    def test_ind_has_data_date(self):
        import pandas as pd
        from fundscorer import market as MK
        s = pd.Series([1.0, 2.0],
                      index=pd.to_datetime(["2026-12-10", "2026-12-11"]))
        ind = MK._ind("margin", s)
        assert ind["data_date"] == "2026-12-11"

    def test_fetch_or_stale_falls_back_to_cache(self, monkeypatch):
        import pandas as pd
        from fundscorer import market as MK
        old = pd.Series([1.0], index=pd.to_datetime(["2026-12-11"]))
        monkeypatch.setattr(MK.D, "_load_cache", lambda key, hours: old)

        def boom():
            raise RuntimeError("network down")

        out = MK._fetch_or_stale(boom, "bond10_yield", "10Y国债", lambda s: None)
        assert out is old

    def test_fetch_or_stale_returns_default_without_cache(self, monkeypatch):
        from fundscorer import market as MK
        monkeypatch.setattr(MK.D, "_load_cache", lambda key, hours: None)

        def boom():
            raise RuntimeError("network down")

        out = MK._fetch_or_stale(boom, "bond10_yield", "10Y国债", lambda s: None,
                                 default="EMPTY")
        assert out == "EMPTY"
