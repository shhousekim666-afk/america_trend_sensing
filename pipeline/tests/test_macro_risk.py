"""물가·금리 위험 경고 단위 테스트(DB·네트워크 불필요)."""
import pandas as pd

from ats.macro_risk import current_risk, evidence
from ats.report import _risk_card, _risk_evidence_card


def _idx(n):
    return pd.date_range("2020-01-31", periods=n, freq="ME")


def _cpi(yoy_path):
    """전년比(%) 경로 → 지수. 첫 12개월은 기준값 100."""
    v = [100.0] * 12
    for y in yoy_path:
        v.append(v[-12] * (1 + y / 100))
    return pd.Series(v, index=_idx(len(v)))


def _t10(chg):
    return pd.Series([3.0] * 12 + [3.0 + chg], index=_idx(13))


def test_levels():
    rising, falling, low = [2, 2, 2.5, 3, 3.5, 4, 4.5], [5, 5, 4.8, 4.5, 4, 3.8, 3.5], [2] * 7
    assert current_risk({"cpi": _cpi(rising), "us10y": _t10(0)})["level"] == "warn"
    assert current_risk({"cpi": _cpi(falling), "us10y": _t10(0)})["level"] == "watch"
    assert current_risk({"cpi": _cpi(low), "us10y": _t10(0)})["level"] == "ok"
    assert current_risk({"cpi": _cpi(low), "us10y": _t10(1.5)})["level"] == "watch"


def test_missing_cpi_is_unknown_not_ok():
    r = current_risk({"us10y": _t10(0)})
    assert r["level"] == "unknown" and "정상이라는 뜻이 아닙니다" in _risk_card(r, [])


def test_missing_rate_still_judges_inflation():
    r = current_risk({"cpi": _cpi([2] * 7)})
    assert r["level"] == "ok" and "가져오지 못했습니다" in _risk_card(r, [])


def test_evidence_uses_only_published_cpi():
    # 물가가 처음 3%를 넘고 오른 달의 경고는 발표되는 다음 달부터 켜져야 한다
    cpi = _cpi([2] * 12 + [4] * 3 + [2] * 24)
    spx = pd.Series(range(100, 100 + len(cpi)), index=cpi.index, dtype=float)
    rows = {x["key"]: x for x in evidence({"cpi": cpi, "sp500": spx})}
    first = cpi.index[24]                      # 4% 가 처음 찍힌 달
    fwd = spx.shift(-12) / spx - 1
    expect = fwd[[first + pd.offsets.MonthEnd(k) for k in (1, 2, 3)]].mean()
    assert rows["warn"]["spx"]["months"] == 3 and rows["warn"]["episodes"] == 1
    assert abs(rows["warn"]["spx"]["mean"] - expect) < 1e-12
    assert "3개월 · 1차례" in _risk_evidence_card(list(rows.values()))
