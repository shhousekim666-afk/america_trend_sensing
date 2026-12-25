"""고정 비중 비교와 월간 리밸런싱 비용(DB·네트워크 불필요)."""
import numpy as np
import pandas as pd
import pytest

from ats.strategy import COST, _average_weights, _run

IDX = pd.date_range("2000-01-31", periods=15, freq="ME")
BASKET = {"growth": {"SPY": 100}, "recession": {"TLT": 100}, "transition": {"SPY": 50, "TLT": 50}}


def test_average_weights_follow_months_actually_held():
    reg = pd.Series(["growth"] * 12 + ["recession"] * 3, index=IDX)
    # 거래 월은 12~15번째(4개월), 직전 달 국면을 따름 → 성장 2, 침체 2
    assert _average_weights(IDX, reg, BASKET) == pytest.approx({"SPY": .5, "TLT": .5})


def test_monthly_rebalance_pays_for_drift():
    rets = pd.DataFrame({"SPY": 0.10, "TLT": 0.0}, index=IDX)
    none = pd.Series(np.nan, index=IDX)
    _, turns, _ = _run(IDX, rets, rets, none, pd.Series("growth", index=IDX), pd.Series(False, index=IDX), {},
                       lambda *a: {"SPY": .5, "TLT": .5}, "none", False)
    drift = 2 * (.55 / 1.05 - .5)
    assert turns[0] == 1 and turns[1:] == pytest.approx([drift] * 3)
    assert COST > 0
