"""최신 신호·확정 국면·과거 성과가 같은 규칙을 쓰는지 검증(DB·네트워크 불필요)."""
from datetime import date

import numpy as np
import pandas as pd
import pytest

from ats.config import load_indicators
from ats.pit import build_timeline
from ats.regime import classify_history, completed, explain_current

INDS = [i for i in load_indicators()["indicators"] if i["axis"] in ("leading", "coincident", "lagging")]
LAST = pd.Timestamp("2020-12-31")


def _monthly(seed=0):
    """실제와 같은 모양: 시장 지표는 이번 달까지, 월간 지표는 시차만큼 늦고, GDP 는 분기."""
    rng = np.random.default_rng(seed)
    out = {}
    for i in INDS:
        end = LAST - pd.offsets.MonthEnd(i.get("pub_lag_months", 0))
        idx = pd.date_range("2010-01-31", end, freq="ME")
        s = pd.Series(100 + rng.normal(0, 1, len(idx)).cumsum(), index=idx)
        if i["id"] == "payems":
            s = pd.Series(np.arange(len(idx)) + 1.0, index=idx)  # 꾸준히 증가
        out[i["id"]] = s.where(idx.month % 3 == 1) if i["freq"] == "quarterly" else s
    return out


@pytest.mark.parametrize("seed", range(5))
def test_last_row_equals_displayed_signal(seed):
    m = _monthly(seed)
    row, ex = classify_history(m).iloc[-1], explain_current(m)
    assert (row["L"], row["C"], row["Lag"]) == ex["vec"]
    assert row["regime"] == ex["regime"]


def test_early_release_still_matches_displayed_signal():
    m = _monthly()
    m["payems"].loc[LAST] = -1e6  # 예상 시차보다 일찍 나온 값
    row, ex = classify_history(m).iloc[-1], explain_current(m)
    assert row["C"] == ex["vec"][1]


def test_gdp_counts_in_months_without_new_gdp():
    m = _monthly()
    up, down = dict(m), dict(m)
    q = m["gdp"].dropna()
    up["gdp"] = pd.Series(np.arange(len(q)) + 1.0, index=q.index).resample("ME").last()
    down["gdp"] = -up["gdp"]
    a, b = classify_history(up)["Lag"], classify_history(down)["Lag"]
    assert (a.iloc[24:] > b.iloc[24:]).all()


def test_monthly_data_is_not_used_before_it_is_published():
    m, shocked = _monthly(), _monthly()
    t = pd.Timestamp("2018-06-30")
    shocked["payems"].loc[t] = -1e6
    a, b = classify_history(m)["C"], classify_history(shocked)["C"]
    assert a[t] == b[t]
    assert b[t + pd.offsets.MonthEnd(1)] < a[t + pd.offsets.MonthEnd(1)]


def test_pit_without_revisions_equals_live_timeline():
    m = _monthly()
    live = classify_history(m)
    pit = build_timeline(m, {}, start="2012-01-01")
    pd.testing.assert_frame_equal(pit[["L", "C", "Lag", "regime"]], live.loc["2012":, ["L", "C", "Lag", "regime"]],
                                  check_freq=False)


def test_pit_uses_stock_index():
    m = _monthly()
    t = m["sp500"].index
    a, b = dict(m), dict(m)
    a["sp500"], b["sp500"] = pd.Series(np.arange(len(t)) + 1.0, t), pd.Series(-np.arange(len(t)) - 1.0, t)
    assert (build_timeline(a, {}, "2012-01-01")["L"] > build_timeline(b, {}, "2012-01-01")["L"]).all()


def test_pit_uses_value_known_at_the_time():
    m = _monthly()
    # 2015-01 고용이 처음엔 급락으로 발표됐다가 2016-01 에 정상으로 수정
    vint = [{"date": d.strftime("%Y-%m-01"), "P_" + (d + pd.Timedelta(days=5)).strftime("%Y%m%d"): str(v)}
            for d, v in m["payems"].items()]
    row = next(r for r in vint if r["date"] == "2015-01-01")
    first = next(k for k in row if k != "date")
    true, row[first] = row[first], "-1000000"
    row["P_20160105"] = true
    base, pit = build_timeline(m, {}, "2012-01-01"), build_timeline(m, {"payems": vint}, "2012-01-01")
    t = pd.Timestamp("2015-02-28")
    assert pit.at[t, "C"] < base.at[t, "C"]
    assert pit.loc["2016-06":, "C"].equals(base.loc["2016-06":, "C"])


def test_running_month_is_not_confirmed():
    h = classify_history(_monthly())
    assert completed(h, date(2020, 12, 25)).index[-1] == pd.Timestamp("2020-11-30")
    assert completed(h, date(2021, 1, 1)).index[-1] == LAST
