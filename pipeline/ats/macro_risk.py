"""물가·금리 위험 경고 — 국면 판정과 별개의 보조 신호(권고 비중은 바꾸지 않는다).

국면 엔진은 CPI 상승을 후행축의 확장 기여로 읽어 2022년형 물가·금리 충격을 위험으로 보지 못한다.
- warn : CPI 전년比 3% 이상이면서 6개월 전보다 높다(높고 오르는 중)
- watch: CPI 3% 이상이지만 6개월 전보다 높지 않다, 또는 10년물 금리가 1년 새 1%p 이상 올랐다
금리 급등은 과거에 그것만으로 주식 성과가 나쁘지 않았기 때문에 watch 까지만 올린다.
"""

import pandas as pd

CPI_HIGH = 3.0      # 전년比 %, 연준 목표(2%) + 1%p
CPI_LOOKBACK = 6    # 개월
RATE_JUMP = 1.0     # 10년물 12개월 변화 %p
LABEL = {"warn": "경고", "watch": "주의", "ok": "정상", "unknown": "확인 불가"}


def _cpi_yoy(cpi: pd.Series) -> pd.Series:
    """월말 CPI 지수 → 전년比 %. 발표가 빠진 달은 직전 값으로 최대 2개월만 메운다."""
    s = cpi.asfreq("ME").ffill(limit=2)
    return (s / s.shift(12) - 1) * 100


def _inflation_flags(yoy: pd.Series) -> pd.DataFrame:
    high = yoy >= CPI_HIGH
    return pd.DataFrame({"high": high, "rising": high & (yoy > yoy.shift(CPI_LOOKBACK))})


def current_risk(monthly: dict) -> dict:
    """최신 발표값 기준 상태. CPI 가 없으면 '정상'이 아니라 unknown."""
    cpi, t10 = monthly.get("cpi"), monthly.get("us10y")
    out = {"level": "unknown", "cpi": None, "cpi_prev": None, "cpi_month": None,
           "cpi_high": False, "cpi_up": False,
           "t10": None, "t10_chg": None, "rate_jump": False}
    if t10 is not None:
        t = t10.dropna()
        if len(t) > 12:
            out["t10"] = round(float(t.iloc[-1]), 2)
            out["t10_chg"] = round(float(t.iloc[-1] - t.iloc[-13]), 2)
            out["rate_jump"] = out["t10_chg"] >= RATE_JUMP
    yoy = _cpi_yoy(cpi.dropna()).dropna() if cpi is not None else pd.Series(dtype=float)
    if len(yoy) > CPI_LOOKBACK:
        f = _inflation_flags(yoy).iloc[-1]
        out.update(cpi=round(float(yoy.iloc[-1]), 1),
                   cpi_prev=round(float(yoy.iloc[-1 - CPI_LOOKBACK]), 1),
                   cpi_month=yoy.index[-1].month, cpi_high=bool(f["high"]),
                   cpi_up=bool(yoy.iloc[-1] > yoy.iloc[-1 - CPI_LOOKBACK]))
        out["level"] = "warn" if f["rising"] else "watch" if f["high"] or out["rate_jump"] else "ok"
    elif out["rate_jump"]:
        out["level"] = "watch"
    out["label"] = LABEL[out["level"]]
    return out


def evidence(monthly: dict, curves: dict | None = None) -> list[dict]:
    """물가 경고가 켜진 달과 아닌 달의 이후 12개월 성과(S&P500 가격, 공격형 바스켓).

    CPI 는 다음 달에 발표되므로 1개월 늦춰 그 시점에 알 수 있던 값만 쓴다."""
    cpi, spx = monthly.get("cpi"), monthly.get("sp500")
    if cpi is None or spx is None:
        return []
    yoy = _cpi_yoy(cpi.dropna()).dropna()
    warn = _inflation_flags(yoy)["rising"].iloc[CPI_LOOKBACK:].shift(1).dropna().astype(bool)
    basket = None
    if curves and curves.get("basket") and len(curves["basket"]) == len(curves.get("dates", [])):
        basket = pd.Series(curves["basket"], index=pd.to_datetime(curves["dates"]))

    def stat(price, mask):
        fwd = (price.shift(-12) / price - 1).reindex(mask.index)[mask].dropna()
        if fwd.empty:
            return None
        return {"months": len(fwd), "mean": float(fwd.mean()), "loss": float((fwd < 0).mean())}
    fwd_ok = (spx.shift(-12) / spx).reindex(warn.index).notna()
    rows = []
    for key, mask in (("warn", warn), ("other", ~warn)):
        m = mask & fwd_ok
        rows.append({"key": key, "episodes": int((m & ~m.shift(1, fill_value=False)).sum()),
                     "spx": stat(spx, mask), "basket": stat(basket, mask) if basket is not None else None})
    return rows
