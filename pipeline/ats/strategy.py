"""전략 백테스트 (Phase 3 격상) — 국면 로테이션 vs SPY, 변형 비교.

E. 벤치마크 대비: CAGR/MDD/Sharpe/회전율 (거래비용 차감).
F. 리스크관리: 국면별 베타 + SPY 10M MA 추세필터.
G. 수익+방어 균형(사용자 지침): 순수 방어는 수익을 절반으로 깎는다 → '국면틸트' 변형.
   - 위험-on(회복/성장)은 고베타 QQQ로 갈아타 상승을 더 먹는다.
   - 추세필터를 '방어 국면에서만' 적용 → 좋은 국면엔 신호를 신뢰하고 풀투자(노출↑).
룩어헤드 방어: 국면은 발표 시차를 적용한 월말 판정을 다음 달에 적용(vintage 는 pit.py).
"""

import numpy as np
import pandas as pd
from sqlalchemy import select

from .config import load_universe
from .db import SessionLocal
from .models import MacroSeries, MarketPrice
from .regime import classify_history

RISK = {"recovery": 1.0, "growth": 1.0, "slowdown": 0.6, "recession": 0.25, "transition": 0.5}
COST = 0.003          # 편도 거래비용: 스프레드+슬리피지 포함 현실화(기존 0.1%는 거래세 수준)
CASH_MRET = 0.0
TOPN = 4


def _risk_free_monthly(index):
    """DB에 수집된 FRED DGS3MO(연%)를 월 무위험수익률로 변환.

    백테스트 중 네트워크를 다시 호출하지 않아 CLI·대시보드·CI가 항상
    동일한 Sharpe를 산출한다. 수집 전 DB는 None으로 폴백한다."""
    with SessionLocal() as session:
        rows = session.execute(
            select(MacroSeries.obs_date, MacroSeries.value)
            .where(MacroSeries.series_id == "risk_free_3m")
            .order_by(MacroSeries.obs_date)
        ).all()
    if not rows:
        return None
    s = pd.Series({pd.Timestamp(d): v for d, v in rows}).sort_index()
    s = s.resample("ME").last().ffill() / 100.0 / 12.0  # 연% → 월 단순수익률
    return s.reindex(index).ffill().fillna(0.0)


def _monthly_prices(session, symbols):
    rows = session.execute(
        select(MarketPrice.symbol, MarketPrice.obs_date, MarketPrice.close)
    ).all()
    df = pd.DataFrame(rows, columns=["symbol", "d", "close"])
    df = df[df["symbol"].isin(symbols)]
    if df.empty:
        return pd.DataFrame()
    df["d"] = pd.to_datetime(df["d"])
    return df.pivot_table(index="d", columns="symbol", values="close").resample("ME").last()


# ── 섹터선택 변형: (prev, reg, rets, mom6, spym, pb) → {sector: 비중(합≤1)} ──
def _favored(reg, pb, cols):
    if isinstance(reg, str) and reg in pb:
        return [s for s in pb[reg]["sector_etfs"] if s in cols]
    return []


def _eqw(picks):
    return {s: 1 / len(picks) for s in picks} if picks else {}


def sel_spy(prev, reg, rets, mom6, spym, pb):
    return {"SPY": 1.0}


def sel_current(prev, reg, rets, mom6, spym, pb):
    fav = _favored(reg, pb, rets.columns)
    strong = [s for s in fav if pd.notna(mom6.at[prev, s]) and mom6.at[prev, s] > 0]
    return _eqw(strong[:TOPN])


def sel_top2(prev, reg, rets, mom6, spym, pb):
    fav = _favored(reg, pb, rets.columns)
    strong = sorted([s for s in fav if pd.notna(mom6.at[prev, s]) and mom6.at[prev, s] > 0],
                    key=lambda s: mom6.at[prev, s], reverse=True)
    return _eqw(strong[:2])


def sel_momwt(prev, reg, rets, mom6, spym, pb):
    fav = _favored(reg, pb, rets.columns)
    strong = sorted([s for s in fav if pd.notna(mom6.at[prev, s]) and mom6.at[prev, s] > 0],
                    key=lambda s: mom6.at[prev, s], reverse=True)[:TOPN]
    if not strong:
        return {}
    wts = {s: mom6.at[prev, s] for s in strong}
    z = sum(wts.values())
    return {s: w / z for s, w in wts.items()}


def sel_relstr(prev, reg, rets, mom6, spym, pb):
    fav = _favored(reg, pb, rets.columns)
    base = spym.get(prev, 0) or 0
    strong = sorted([s for s in fav if pd.notna(mom6.at[prev, s]) and mom6.at[prev, s] > base],
                    key=lambda s: mom6.at[prev, s], reverse=True)
    return _eqw(strong[:TOPN])


def sel_allmom(prev, reg, rets, mom6, spym, pb):
    cols = [c for c in mom6.columns if c != "SPY"]
    strong = sorted([s for s in cols if pd.notna(mom6.at[prev, s]) and mom6.at[prev, s] > 0],
                    key=lambda s: mom6.at[prev, s], reverse=True)
    return _eqw(strong[:TOPN])


# 수익+방어 균형(지침 G): 위험-on은 고베타 QQQ, 방어 국면은 SPY(+베타 축소). 필터는 방어 국면에만.
RISK_ON = ("recovery", "growth")


def sel_regime_tilt(prev, reg, rets, mom6, spym, pb):
    if reg in RISK_ON:
        return {"QQQ": 1.0}
    return {"SPY": 1.0}


_BASKET = {}      # 공격형(권고) 바스켓 — universe regime_index_basket
_BASKET_BAL = {}  # 균형형(참고) 바스켓 — universe regime_index_basket_balanced


def sel_basket(prev, reg, rets, mom6, spym, pb):
    """공격형 — 실제 화면 권고 바스켓 그대로(검증=권고 일치). QQQ 중심+안전슬리브."""
    b = _BASKET.get(reg if isinstance(reg, str) and reg in _BASKET else "transition", {})
    return {k: v / 100 for k, v in b.items()}


def sel_basket_bal(prev, reg, rets, mom6, spym, pb):
    """균형형 — 분산 강화 바스켓(낙폭 최소·Sharpe 최고)."""
    b = _BASKET_BAL.get(reg if isinstance(reg, str) and reg in _BASKET_BAL else "transition", {})
    return {k: v / 100 for k, v in b.items()}


# (key, label, select_fn, filter_mode, use_beta): filter_mode='all'/'defensive'/'none'
# 바스켓은 비중 자체가 위험노출을 표현 → use_beta=False, 필터 없음(방어 내장).
VARIANTS = [
    ("basket", "공격형 — 권고 바스켓(QQQ중심+침체방어)", sel_basket, "none", False),
    ("basket_bal", "균형형 — 분산 바스켓(낙폭 축소)", sel_basket_bal, "none", False),
    ("spy_timed", "SPY 국면타이밍(순수방어)", sel_spy, "all", True),
    ("current", "섹터 favored 상위4(섹터선택 알파없음 참고)", sel_current, "all", True),
]


def _run(idx, rets, mom6, spym, regime_s, spy_off, pb, select_fn, filter_mode="all", use_beta=True):
    eq, prev_w = 1.0, {}
    curve, turns, expo = [], [], []
    for t in idx:
        loc = rets.index.get_loc(t)
        if loc < 11:
            continue
        prev = rets.index[loc - 1]
        reg = regime_s.get(prev)
        beta = (RISK.get(reg, 0.5) if isinstance(reg, str) else 0.5) if use_beta else 1.0
        apply_filter = filter_mode == "all" or (filter_mode == "defensive" and reg not in RISK_ON)
        w = {}
        if not (apply_filter and bool(spy_off.get(prev, False))):
            targets = select_fn(prev, reg, rets, mom6, spym, pb)
            w = {s: beta * wt for s, wt in targets.items()}
        keys = set(w) | set(prev_w)
        turn = sum(abs(w.get(k, 0) - prev_w.get(k, 0)) for k in keys)
        turns.append(turn); expo.append(sum(w.values()))
        r = sum(w.get(s, 0) * (rets.at[t, s] if pd.notna(rets.at[t, s]) else 0) for s in w)
        r += (1 - sum(w.values())) * CASH_MRET - turn * COST
        eq *= (1 + r)
        # 다음 리밸런싱은 가격 변동으로 달라진 비중에서 목표로 되돌리는 거래
        grown = {s: v * (1 + (rets.at[t, s] if pd.notna(rets.at[t, s]) else 0)) for s, v in w.items()}
        total = sum(grown.values()) + 1 - sum(w.values())
        prev_w = {s: v / total for s, v in grown.items()}
        curve.append((t, eq))
    return curve, turns, expo


def _average_weights(idx, regime_s, basket) -> dict:
    """국면 전환 전략이 실제로 들고 있던 비중의 기간 평균 — 바꾸지 않았을 때와 비교하는 기준."""
    regs = [regime_s.get(idx[k - 1]) for k in range(11, len(idx))]
    out: dict[str, float] = {}
    for r in regs:
        for s, w in basket.get(r if isinstance(r, str) and r in basket else "transition", {}).items():
            out[s] = out.get(s, 0.0) + w / 100 / len(regs)
    return out


def _stats(curve, label, key, rf_m=None):
    s = pd.Series(dict(curve))
    r = s.pct_change().dropna()
    n = len(s)
    ex = r - rf_m.reindex(r.index).fillna(0.0) if rf_m is not None else r  # 초과수익(무위험 차감)
    return {
        "key": key, "label": label,
        "total_return": round(s.iloc[-1] - 1, 3),
        "cagr": round(s.iloc[-1] ** (12 / n) - 1, 3),
        "mdd": round((s / s.cummax() - 1).min(), 3),
        "sharpe": round(ex.mean() / ex.std() * np.sqrt(12), 2) if ex.std() else 0,
        "months": n,
    }


def _window_stats(curve, start, end, rf_m=None):
    """자산곡선에서 특정 기간의 수익·MDD를 추출한다."""
    if not curve:
        return None
    s = pd.Series(dict(curve)).sort_index()
    s = s[(s.index >= pd.Timestamp(start)) & (s.index <= pd.Timestamp(end))]
    if len(s) < 2:
        return None
    r = s.pct_change().dropna()
    ex = r - rf_m.reindex(r.index).fillna(0.0) if rf_m is not None else r
    return {
        "start": s.index[0].date().isoformat(), "end": s.index[-1].date().isoformat(),
        "return": round(float(s.iloc[-1] / s.iloc[0] - 1), 3),
        "mdd": round(float((s / s.cummax() - 1).min()), 3),
        "sharpe": round(float(ex.mean() / ex.std() * np.sqrt(12)), 2) if ex.std() else 0.0,
        "months": int(len(s)),
    }


def _period_analysis(curves, rf_m, idx):
    """5년 롤링 성과와 주요 위기구간 성과를 요약한다."""
    keys = [k for k in ("benchmark", "basket", "basket_bal") if k in curves]
    rolling = {}
    for key in keys:
        curve = curves[key]
        s = pd.Series(dict(curve)).sort_index()
        windows = []
        for end_pos in range(59, len(s)):
            end = s.index[end_pos]
            start = s.index[end_pos - 59]
            stat = _window_stats(curve, start, end, rf_m)
            if stat:
                stat["end"] = end.date().isoformat()
                windows.append(stat)
        if windows:
            latest = windows[-1]
            rolling[key] = {
                "window_months": 60,
                "latest": latest,
                "worst_return": min(windows, key=lambda x: x["return"]),
                "worst_mdd": min(windows, key=lambda x: x["mdd"]),
            }

    crises = {
        "2008 금융위기": ("2008-01-31", "2009-12-31"),
        "2020 코로나 충격": ("2020-02-29", "2020-06-30"),
        "2022 금리·성장 충격": ("2022-01-31", "2022-12-31"),
    }
    crisis = {name: {key: _window_stats(curves[key], start, end, rf_m)
                     for key in keys}
              for name, (start, end) in crises.items()}
    return {"rolling": rolling, "crisis": crisis}


def _stress_analysis(uni):
    """국면별 바스켓에 한 회의 충격을 적용한 단순 시나리오.
    예측값이 아니라 포지션 크기와 상반된 상관관계를 점검하는 보조 지표다."""
    shocks = {
        "일반 리스크오프": {"equity": -0.10, "TLT": 0.03, "GLD": 0.02, "SHY": 0.005},
        "급격한 침체": {"equity": -0.30, "TLT": 0.10, "GLD": 0.08, "SHY": 0.01},
        "금리 급등": {"equity": -0.15, "TLT": -0.15, "GLD": -0.05, "SHY": 0.01},
    }
    baskets = uni.get("regime_index_basket", {})
    out = {}
    for regime, basket in baskets.items():
        out[regime] = {}
        for scenario, shock in shocks.items():
            impact = 0.0
            for symbol, weight in basket.items():
                if symbol in ("TLT", "GLD", "SHY"):
                    move = shock[symbol]
                elif symbol in ("EEM", "EFA", "IWM"):
                    move = shock["equity"] * 1.15
                elif symbol == "QQQ":
                    move = shock["equity"] * 1.10
                else:
                    move = shock["equity"]
                impact += weight / 100.0 * move
            out[regime][scenario] = round(impact, 3)
    return {"scenarios": list(shocks), "by_regime": out}


def backtest_strategy(start="2006-01-01", hist=None) -> dict:
    uni = load_universe()
    pb = uni["regime_playbook"]
    _BASKET.clear()
    _BASKET.update(uni.get("regime_index_basket", {}))  # 공격형(권고) 바스켓 주입
    _BASKET_BAL.clear()
    _BASKET_BAL.update(uni.get("regime_index_basket_balanced", {}))  # 균형형(참고)
    sector_syms = list(uni["sector_etfs"])
    asset_syms = list(uni.get("index_etfs", {}))  # SPY/QQQ/IWM/DIA/TLT/GLD/SHY 등 — 국면틸트용
    if hist is None:  # 기본: 개정 데이터 국면. PIT는 발표시점 국면 타임라인 주입.
        hist = classify_history()
    if hist.empty:
        return {"error": "데이터 없음"}
    with SessionLocal() as session:
        px = _monthly_prices(session, sorted(set(sector_syms + asset_syms + ["SPY"])))
    if px.empty or "SPY" not in px:
        return {"error": "시장데이터 없음"}

    rets = px.pct_change()
    spy_off = px["SPY"] < px["SPY"].rolling(10).mean()
    mom6 = (1 + rets).rolling(6).apply(np.prod, raw=True) - 1
    spym = mom6["SPY"]
    regime_s = hist["regime_s"].reindex(rets.index).ffill()
    idx = rets.index[rets.index >= pd.Timestamp(start)]
    rf_m = _risk_free_monthly(rets.index)  # Sharpe = 초과수익 기준(무위험수익률 차감)

    # 벤치마크: SPY 단순보유(필터·베타 없음)
    bench = []
    beq = 1.0
    for t in idx:
        if rets.index.get_loc(t) < 11:
            continue
        beq *= (1 + (rets.at[t, "SPY"] if pd.notna(rets.at[t, "SPY"]) else 0))
        bench.append((t, beq))
    benchmark = _stats(bench, "SPY 단순보유", "benchmark", rf_m)

    # QQQ 단순보유(적립식 비교군 — '그냥 QQQ에 매달')
    qqq_bh = []
    qeq = 1.0
    for t in idx:
        if rets.index.get_loc(t) < 11:
            continue
        qr = rets.at[t, "QQQ"] if ("QQQ" in rets.columns and pd.notna(rets.at[t, "QQQ"])) else 0
        qeq *= (1 + qr)
        qqq_bh.append((t, qeq))

    variants, curves = [], {"dates": [t.date().isoformat() for t, _ in bench], "benchmark": [round(v, 3) for _, v in bench]}
    raw_curves = {"benchmark": bench, "qqq_bh": qqq_bh}
    for key, label, fn, fmode, ubeta in VARIANTS:
        curve, turns, expo = _run(idx, rets, mom6, spym, regime_s, spy_off, pb, fn, fmode, ubeta)
        st = _stats(curve, label, key, rf_m)
        st["ann_turnover"] = round(np.mean(turns) * 12, 2)
        st["avg_exposure"] = round(float(np.mean(expo)), 2)
        st["excess_cagr"] = round(st["cagr"] - benchmark["cagr"], 3)
        variants.append(st)
        curves[key] = [round(v, 3) for _, v in curve]
        raw_curves[key] = curve

    # 고정 비중 비교: 공격형의 평균 비중을 기간 내내 유지(비용·리밸런싱 방식 동일)
    avg = _average_weights(rets.index[max(rets.index.get_loc(idx[0]) - 11, 0):], regime_s, _BASKET)
    safe = set(uni.get("safe_assets", []))
    fcurve, _, _ = _run(idx, rets, mom6, spym, regime_s, spy_off, pb, lambda *a: avg, "none", False)
    fixed = _stats(fcurve, "평균 비중 고정", "fixed_mix", rf_m)
    fixed["equity_pct"] = round(100 * sum(w for s, w in avg.items() if s not in safe))

    best = max(variants, key=lambda v: v["sharpe"])
    return {
        "period": f"{bench[0][0].date()} ~ {bench[-1][0].date()}",
        "benchmark": benchmark, "variants": variants, "best": best["key"],
        "params": {"cost_oneway": COST, "trend_filter": "SPY 10M MA", "risk_beta": RISK,
                   "risk_free": "DB:FRED DGS3MO" if rf_m is not None else "0% (DGS3MO 미수집)"},
        "curves": curves, "fixed_mix": fixed,
        "analysis": _period_analysis(raw_curves, rf_m, idx),
        "stress": _stress_analysis(uni),
        "dca": _build_dca(raw_curves, rets, idx, regime_s,
                          {"basket": _BASKET, "basket_bal": _BASKET_BAL}),
    }


def _monthly_rets_from_curve(curve):
    """누적 자산곡선(시작 1.0 가정) → 월별 수익률 리스트."""
    out, prev = [], 1.0
    for _, e in curve:
        out.append(e / prev - 1.0 if prev else 0.0)
        prev = e
    return out


def _dca_metrics(vals, paids, contrib):
    """평가액·납입 경로 → 수익배수 / money-weighted IRR(이분법) / 평가액 MDD."""
    n = len(vals)
    V, paid = (vals[-1], paids[-1]) if n else (0.0, 0.0)
    if n == 0 or V <= 0:
        return None

    def npv(rm):  # 월 t(0..n-1) 납입 -contrib, 종료시 +V
        return sum(-contrib / (1 + rm) ** t for t in range(n)) + V / (1 + rm) ** n
    irr = None
    if npv(-0.5) > 0 > npv(1.0):
        lo, hi = -0.5, 1.0
        for _ in range(80):
            mid = (lo + hi) / 2
            if npv(mid) > 0:
                lo = mid
            else:
                hi = mid
        irr = (1 + (lo + hi) / 2) ** 12 - 1
    peak, mdd = -1.0, 0.0
    for v in vals:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, v / peak - 1)
    return {"final": V, "paid": paid, "multiple": round(V / paid, 2),
            "irr": round(irr, 3) if irr is not None else None, "mdd": round(mdd, 3),
            "vals": vals, "paids": paids}


def _dca_single(rets, contrib=1.0):
    """단일자산(SPY/QQQ) 적립 — 리밸런싱 없음."""
    V, paid, vals, paids = 0.0, 0.0, [], []
    for r in rets:
        V = (V + contrib) * (1 + r)
        paid += contrib
        vals.append(V); paids.append(paid)
    return _dca_metrics(vals, paids, contrib)


def _dca_basket(rets, idx, regime_s, basket, contrib=1.0, cost=COST):
    """현실적 국면 적립(사용자 요청): 종목별 포지션 추적.
    - 매월 신규 납입금은 '현재 국면' 자산으로만 매입(겹치는 자산은 자연 누적).
    - 국면 전환 시에만 기존 보유분 전체를 새 국면 비중으로 교체(겹치는 QQQ 등은 유지, 바뀐 부분만 매매) — 회전비용은 바뀐 부분에만.
    - 같은 국면 구간에선 기존 보유분 리밸런싱 안 함(winner 가 흐르게 둠)."""
    pos: dict[str, float] = {}
    paid, vals, paids, prev_reg = 0.0, [], [], None
    for t in idx:
        loc = rets.index.get_loc(t)
        if loc < 11:
            continue
        reg = regime_s.get(rets.index[loc - 1])  # 1M lag(타 백테스트와 동일)
        tb = basket.get(reg if isinstance(reg, str) and reg in basket else "transition", {})
        tgt = {a: w / 100.0 for a, w in tb.items()}
        # 전환 시에만 기존 보유분 교체(바뀐 부분 회전비용)
        if pos and reg != prev_reg:
            V = sum(pos.values())
            if V > 0:
                allk = set(pos) | set(tgt)
                tofrac = sum(abs(tgt.get(a, 0) - pos.get(a, 0) / V) for a in allk)
                Vnet = V * (1 - tofrac * cost)
                pos = {a: Vnet * w for a, w in tgt.items()}
        # 신규 납입금 → 현재 국면 자산
        for a, w in tgt.items():
            pos[a] = pos.get(a, 0.0) + contrib * w
        paid += contrib
        # 그달 수익
        for a in list(pos):
            r = rets.at[t, a] if (a in rets.columns and pd.notna(rets.at[t, a])) else 0.0
            pos[a] *= (1 + r)
        vals.append(sum(pos.values())); paids.append(paid)
        prev_reg = reg
    return _dca_metrics(vals, paids, contrib)


def _dca_constmix(rets, idx, weights, contrib=1.0, cost=COST):
    """상수혼합 적립 — 매월 고정비율(예: QQQ75/GLD25)로 리밸런싱하며 납입.
    국면/추세 타이밍 없이 금(GLD) 슬리브로 낙폭만 쿠션(검증: QQQ 수익 ~90%·MDD QQQ보다 낮음)."""
    pos, paid, vals, paids = {}, 0.0, [], []
    for t in idx:
        if rets.index.get_loc(t) < 11:
            continue
        V = sum(pos.values()) + contrib
        paid += contrib
        old = {a: pos.get(a, 0.0) for a in set(pos) | set(weights)}
        tgt = {a: V * w for a, w in weights.items()}
        tof = sum(abs(tgt.get(a, 0) - old.get(a, 0)) for a in set(old) | set(tgt)) / V if V else 0
        Vn = V * (1 - tof * cost)
        pos = {a: Vn * w for a, w in weights.items()}
        for a in list(pos):
            r = rets.at[t, a] if (a in rets.columns and pd.notna(rets.at[t, a])) else 0
            pos[a] *= (1 + r)
        vals.append(sum(pos.values())); paids.append(paid)
    return _dca_metrics(vals, paids, contrib)


ROLL_YEARS = 10


def _dca_rolling(rets, idx, regime_s, basket, years=ROLL_YEARS, step=3):
    """시작 시점을 step 개월씩 옮겨 years 년씩 적립한 결과를 SPY 적립과 비교.

    전체 기간 한 번의 결과는 시작·종료 시점 운에 좌우되므로 '몇 번 중 몇 번 나았나'를 본다."""
    idx = [t for t in idx if rets.index.get_loc(t) >= 11]
    n = years * 12

    def single(sym, ix):
        r = rets[sym].reindex(ix).fillna(0.0) if sym in rets.columns else [0.0] * len(ix)
        return _dca_single(list(r))
    mult = {"benchmark": [], "qqq_gld": [], "basket": []}
    for i in range(0, len(idx) - n + 1, step):
        ix = idx[i:i + n]
        for key, d in (("benchmark", single("SPY", ix)),
                       ("qqq_gld", _dca_constmix(rets, ix, {"QQQ": 0.75, "GLD": 0.25})),
                       ("basket", _dca_basket(rets, ix, regime_s, basket))):
            mult[key].append(d["multiple"] if d else float("nan"))
    total = len(mult["benchmark"])
    if not total:
        return {}
    wins = {k: sum(a > b for a, b in zip(v, mult["benchmark"])) for k, v in mult.items() if k != "benchmark"}
    return {"years": years, "windows": total, "wins": wins,
            "median": {k: round(float(np.median(v)), 2) for k, v in mult.items()}}


def _build_dca(raw_curves, rets, idx, regime_s, baskets):
    """적립식 비교: 공격형·균형형은 현실적 국면전환 적립(_dca_basket),
    SPY·QQQ는 단일자산 단순 적립(_dca_single), QQQ/GLD는 상수혼합(_dca_constmix)."""
    rows, curves = [], {}
    plan = [
        ("qqq_bh", "QQQ 적립", lambda: _dca_single(_monthly_rets_from_curve(raw_curves["qqq_bh"]))),
        ("qqq_gld", "QQQ75/GLD25 적립", lambda: _dca_constmix(rets, idx, {"QQQ": 0.75, "GLD": 0.25})),
        ("benchmark", "SPY 적립", lambda: _dca_single(_monthly_rets_from_curve(raw_curves["benchmark"]))),
        ("basket", "공격형 적립(국면)", lambda: _dca_basket(rets, idx, regime_s, baskets["basket"])),
        ("basket_bal", "균형형 적립(국면)", lambda: _dca_basket(rets, idx, regime_s, baskets["basket_bal"])),
    ]
    for k, lab, fn in plan:
        d = fn()
        if not d:
            continue
        rows.append({"key": k, "label": lab, "multiple": d["multiple"],
                     "irr": d["irr"], "mdd": d["mdd"]})
        curves[k] = [round(v, 2) for v in d["vals"]]
        if "paid" not in curves:
            curves["paid"] = [round(v, 2) for v in d["paids"]]
            curves["dates"] = [t.date().isoformat() for t, _ in raw_curves["benchmark"]]
    return {"rows": rows, "curves": curves,
            "rolling": _dca_rolling(rets, idx, regime_s, baskets["basket"])}
