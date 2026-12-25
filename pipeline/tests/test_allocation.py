"""화면 권고 비중 = 백테스트 비중, 성과 문구 = 수치에서 도출되는지 검증(DB·네트워크 불필요)."""
import re

import pytest

from ats.config import load_universe
from ats.recommend import _select_stocks
from ats.regime import _smooth, allocation_state
from ats.report import _headline_perf, _portfolio, _verdict


def test_one_month_signal_does_not_change_allocation():
    raw = ["growth"] * 4 + ["slowdown"]
    st = allocation_state(raw, _smooth(raw), "slowdown")
    assert st["alloc_regime"] == "growth"
    assert st["pending"] and st["signal_months"] == 1 and st["confirm_months"] == 3


def test_confirmed_signal_changes_allocation():
    raw = ["growth"] * 4 + ["slowdown"] * 3
    st = allocation_state(raw, _smooth(raw), "slowdown")
    assert st["alloc_regime"] == "slowdown" and not st["pending"]


def test_recession_confirms_in_two_months():
    raw = ["growth"] * 4 + ["recession"] * 2
    st = allocation_state(raw, _smooth(raw), "recession")
    assert st["alloc_regime"] == "recession" and st["confirm_months"] == 2


def test_no_history_is_transition():
    assert allocation_state([], [], "growth")["alloc_regime"] == "transition"


@pytest.mark.parametrize("regime", ["recovery", "growth", "slowdown", "recession", "transition"])
def test_displayed_weights_equal_backtested_basket(regime):
    uni = load_universe()
    shown = re.findall(r"class='sym'>(\w+)</td>.*?class='wt'>([\d.]+)%", _portfolio(uni, regime))
    assert {s: float(w) for s, w in shown} == uni["regime_index_basket"][regime]


def _row(sym, final, rsi=50, mom=20, gics="A"):
    return {"symbol": sym, "final": final, "rsi": rsi, "mom6m": mom, "gics": gics}


def test_stock_filter_drops_negative_and_extreme():
    rows = [_row("NEG", -0.3), _row("HOTMOM", 2, mom=273), _row("HOTRSI", 2, rsi=80), _row("OK", 0.5)]
    assert [r["symbol"] for r in _select_stocks(rows, 15)] == ["OK"]
    assert _select_stocks([_row("NEG", -0.3)], 15) == []


B = {"cagr": 0.09, "mdd": -0.46, "sharpe": 0.55}
SPY = {"cagr": 0.109, "mdd": -0.51, "sharpe": 0.64}


def test_verdict_follows_numbers():
    assert _verdict(B, SPY) == "SPY 보유보다 수익률은 낮고, 최대낙폭은 얕고, 위험 대비 수익(Sharpe)은 낮습니다."
    assert "높고" in _verdict(SPY, B)


def test_headline_makes_no_claim_without_pit():
    html = _headline_perf({"pit": {"error": "키 없음"}, "strategy": {}})
    assert "우위를 말할 수 없습니다" in html and "검증 결과 없음" in html
