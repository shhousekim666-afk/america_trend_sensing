"""PIT(발표시점, point-in-time) 백테스트.

각 결정월 T 에 대해 **그 시점에 실제로 알려져 있던 vintage 값**으로 국면을 재분류한다.
화면의 신호·개정 데이터 백테스트와 규칙(regime.timeline)은 같고 매크로 값만 다르다.

- 매크로: ALFRED vintage (FRED_API_KEY 필요). vintage 가 없는 시기는 발표 시차를 적용한 개정값
- 시장·비개정 지표(주가·금리차·신용스프레드·실업청구): DB 월말값 그대로
"""
import pandas as pd
from datetime import datetime, timezone

from .db import SessionLocal
from .regime import (_contribution, _load_monthly, as_known, classify_history, di_indicators,
                     evaluate, timeline)
from .sources import alfred
from .strategy import backtest_strategy

# 시장·비개정 지표: 개정이 없어 vintage 불필요(일간은 vintage 수가 한도 초과) → 현재값=발표시점값.
# 개정되는 건 월간 매크로(고용/GDP/물가/생산/소매 등)뿐 → 이들만 ALFRED vintage 사용.
_MARKET_SERIES = {"t10y2y", "hy_spread", "initial_claims", "sp500"}


def fetch_vintages(key: str) -> dict:
    """개정되는 월간 매크로의 vintage. 하나라도 못 받으면 예외 — 개정값을 발표시점 값처럼 쓰지 않는다."""
    return {i["id"]: alfred.fetch_vintages(i["series_id"], key)
            for i in di_indicators() if i["id"] not in _MARKET_SERIES}


def build_timeline(monthly: dict, vint: dict, start: str = "2006-01-01") -> pd.DataFrame:
    """결정월별로 그때 알려진 값만으로 판정한 타임라인. vint 가 비면 classify_history 와 같다."""
    inds = [i for i in di_indicators() if i["id"] in monthly]
    last = max(monthly[i["id"]].index[-1] for i in inds)
    months = pd.date_range(start, last, freq="ME")
    effs = {}
    for i in inds:
        sid = i["id"]
        eff = as_known(_contribution(monthly[sid], i), i.get("pub_lag_months", 0), last)
        if vint.get(sid):
            known = {}
            for T in months:
                pv = alfred.pit_values(vint[sid], T.strftime("%Y-%m-%d"))
                if not pv:
                    continue
                s = pd.Series(pv)
                s.index = pd.to_datetime(s.index)
                e = _contribution(s[s.index <= T].sort_index().resample("ME").last(), i).dropna()
                if not e.empty:
                    known[T] = e.iloc[-1]
            eff = pd.concat([eff.drop(eff.index.intersection(list(known))),
                             pd.Series(known, dtype=float)]).sort_index()
        effs[sid] = eff
    return timeline(effs, inds, last).loc[months[0]:]


def _bt_summary(bt: dict) -> dict:
    """백테스트 결과에서 전략별 핵심 지표만 추림."""
    if not bt or "error" in bt:
        return {"error": bt.get("error", "?") if bt else "없음"}
    out = {}
    bench = bt.get("benchmark")
    if bench:
        out["SPY_benchmark"] = {"cagr": bench.get("cagr"), "mdd": bench.get("mdd"),
                                "sharpe": bench.get("sharpe")}
    if bt.get("fixed_mix"):
        out["fixed_mix"] = bt["fixed_mix"]
    for v in bt.get("variants", []):
        out[v.get("key", v.get("label", "?"))] = {
            "cagr": v.get("cagr"), "mdd": v.get("mdd"), "sharpe": v.get("sharpe")}
    return out


def run_pit(start: str = "2006-01-01") -> dict:
    """PIT vs 개정 데이터 비교(NBER 검증 + 전략 백테스트). 키 없으면 error."""
    key = alfred.api_key()
    if not key:
        return {"error": "FRED_API_KEY 미설정 — ALFRED 발표시점 데이터 접근 불가. "
                         "https://fredaccount.stlouisfed.org 에서 무료 발급 후 환경변수 설정."}
    with SessionLocal() as session:
        monthly = _load_monthly(session)
    # 같은 규칙으로 두 타임라인 생성 — 유일한 차이는 값(발표시점 vs 개정)
    # 첫 거래 월은 직전 월말 판정을 따르므로 한 달 앞부터 만든다
    first = (pd.Timestamp(start) - pd.offsets.MonthEnd(1)).strftime("%Y-%m-%d")
    pit = build_timeline(monthly, fetch_vintages(key), first)
    rev = classify_history(monthly)
    if pit.empty or rev.empty:
        return {"error": "PIT 재구성 실패(vintage 데이터 없음)"}
    pit_bt = backtest_strategy(start=start, hist=pit)
    pit_dca = pit_bt.get("dca", {})
    return {
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pit_months": int(len(pit.loc[start:])),
        "rev_months": int(len(rev.loc[start:])),
        "pit_eval": evaluate(hist=pit.loc[start:]),
        "rev_eval": evaluate(hist=rev.loc[start:]),
        "pit_strategy": _bt_summary(pit_bt),
        "pit_dca": {"rows": pit_dca.get("rows", []), "rolling": pit_dca.get("rolling", {})},
        "rev_strategy": _bt_summary(backtest_strategy(start=start, hist=rev)),
    }
