"""판정이 바뀌는 조건·적립식 안내 단위 테스트(DB·네트워크 불필요)."""
import numpy as np
import pandas as pd

from ats.config import load_universe
from ats.regime import KOR, _match, switch_conditions
from ats.report import _dca_card, _switch_card
from ats.strategy import _dca_rolling


def _explain(spec, cur=None):
    """spec: [(id, axis, weight, raw_dir, invert)]"""
    per = [{"id": i, "name": i, "axis": a, "weight": w, "raw_dir": d, "invert": inv,
            "cur": (cur or {}).get(i, 10.0)} for i, a, w, d, inv in spec]
    di = {}
    for ax in ("leading", "coincident", "lagging"):
        g = [p for p in per if p["axis"] == ax]
        di[ax] = sum((-p["raw_dir"] if p["invert"] else p["raw_dir"]) * p["weight"] for p in g) / sum(p["weight"] for p in g)
    r, c, _, _ = _match(di["leading"], di["coincident"], di["lagging"])
    return {"per": per, "di": di, "regime": r, "regime_kr": KOR[r], "confidence": c}


GROWTH = [("L1", "leading", 1, 1, False), ("L2", "leading", 1, 1, False), ("L3", "leading", 1, 1, True),
          ("C1", "coincident", 1, 1, False), ("G1", "lagging", 1, 1, False)]


def _cfg(ex, **gates):
    return [{"id": p["id"], **gates.get(p["id"], {})} for p in ex["per"]]


def test_single_flip_matches_direct_recalculation():
    ex = _explain(GROWTH)
    assert ex["regime"] == "growth"
    sw = switch_conditions(ex, _cfg(ex))
    got = {o["items"][0]["name"]: o["regime"] for o in sw["single"]}
    for p in ex["per"]:
        flipped = [(q["id"], q["axis"], q["weight"], -q["raw_dir"] if q is p else q["raw_dir"], q["invert"]) for q in ex["per"]]
        new = _explain(flipped)["regime"]
        assert got.get(p["id"]) == (new if new != "growth" else None)
    assert got


def test_inverted_curve_gate_blocks_positive_flip():
    # 역전 중에는 금리차가 올라도 +기여가 0 까지만 → 게이트가 없을 때보다 덜 움직인다
    spec = [("curve", "leading", 1, -1, False), ("C1", "coincident", 1, 1, False),
            ("C2", "coincident", 1, -1, False), ("G1", "lagging", 1, 1, False)]
    ex = _explain(spec, {"curve": -0.5})
    gated = switch_conditions(ex, _cfg(ex, curve={"gate_inverted_curve": True}))
    free = switch_conditions(ex, _cfg(ex))

    def names(s):
        return {i["name"] for o in s["single"] for i in o["items"]}
    assert "curve" in names(free) and "curve" not in names(gated)


def test_switch_card_states_direction_and_weight_change():
    ex = _explain(GROWTH)
    ex["switch"] = {"single": [{"items": [{"name": "신규주문", "new_dir": -1}], "regime": "slowdown",
                                "regime_kr": "둔화", "confidence": 0.8}], "pairs": [], "total": 13}
    html = _switch_card(ex, {"alloc_regime": "growth"}, load_universe())
    assert "신규주문 하락" in html and "3개월 이어지면 주식 95% → 75%" in html


def _rows(basket):
    return [{"key": "benchmark", "multiple": 4.7, "irr": .13, "mdd": -.27},
            {"key": "basket", "multiple": basket, "irr": .11, "mdd": -.27}]


def test_dca_message_follows_numbers_and_prefers_pit():
    rev = {"dca": {"rows": _rows(9.0)}}
    worse = _dca_card({"strategy": rev, "pit": {"pit_dca": {"rows": _rows(3.5)}}})
    assert "SPY를 꾸준히 사는 쪽이" in worse and "3.5배" in worse and "9.0배" not in worse
    better = _dca_card({"strategy": rev, "pit": {"error": "키 없음"}})
    assert "비중을 바꾼 쪽이" in better and "나중에 수정된 데이터" in better


def test_rolling_counts_wins_against_spy():
    idx = pd.date_range("2000-01-31", periods=11 + 24 + 6, freq="ME")
    rets = pd.DataFrame({"SPY": 0.01, "QQQ": 0.02, "GLD": 0.02}, index=idx)
    reg = pd.Series("growth", index=idx)
    out = _dca_rolling(rets, idx, reg, {"growth": {"SPY": 50, "CASH": 50}}, years=2, step=3)
    assert out["windows"] == 3 and out["wins"] == {"qqq_gld": 3, "basket": 0}
    assert np.isclose(out["median"]["benchmark"], sum(1.01 ** k for k in range(1, 25)) / 24, atol=0.01)
