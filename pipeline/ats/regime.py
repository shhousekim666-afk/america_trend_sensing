"""경기 국면 판정 엔진 (Phase 2) + 백테스트(Phase 3).

지침 §2: 선행/동행/후행 3축의 방향(확산지수) → 4국면 거리매칭 + 신뢰도 + 중립(Transition).
원작자 순차 게이트(§1.5.2)는 detail 로 병기. 침체 트리거(§2.3)는 TE Forecast 로 오버레이.
"""

import json
import math

import numpy as np
import pandas as pd
from sqlalchemy import select

from .config import load_indicators
from .db import SessionLocal
from .models import MacroSeries, TEHeadline

AXES = ["leading", "coincident", "lagging"]
KOR = {"recovery": "회복", "growth": "성장", "slowdown": "둔화",
       "recession": "침체", "transition": "전환(중립)"}

# 국면 원형 벡터 (선행, 동행, 후행) ∈ {-1,0,1}  — 지침 §2.2
ARCHETYPES = {
    "recovery":  (1, 0, -1),
    "growth":    (1, 1, 1),
    "slowdown":  (-1, 0, 1),
    "recession": (-1, -1, -1),
}
DI_THRESHOLD = 0.33       # 확산지수 라벨 임계(표시용)
SOFTMAX_BETA = 1.6        # 신뢰도 연속화 softmax 민감도
TRANSITION_MIN_PROB = 0.5  # 최상위 확률 미만이면 중립
TRANSITION_MARGIN = 0.15   # 1·2위 확률차 미만이면 중립


def _match(L, C, Lag):
    """연속 축 DI 벡터 → 4국면 거리 → softmax 확률 → (국면, 신뢰도, 거리, 확률).

    정수라벨 거리매칭은 신뢰도가 양자화돼 Transition 이 거의 안 떴음(에이전트 공통 지적).
    연속 DI 로 유클리드 거리 + softmax 하여 중간 신뢰도/중립이 실제 작동하게 함.
    """
    vec = (L, C, Lag)
    dists = {r: math.dist(vec, arc) for r, arc in ARCHETYPES.items()}
    ex = {r: math.exp(-SOFTMAX_BETA * d * d) for r, d in dists.items()}
    z = sum(ex.values()) or 1.0
    probs = {r: ex[r] / z for r in ex}
    ranked = sorted(probs, key=probs.get, reverse=True)
    top, second = ranked[0], ranked[1]
    if probs[top] < TRANSITION_MIN_PROB or (probs[top] - probs[second]) < TRANSITION_MARGIN:
        regime = "transition"
    else:
        regime = top
    return regime, round(probs[top], 2), dists, probs


def _contribution(s: pd.Series, ind: dict) -> pd.Series:
    """지표 시계열 → 경기 기여 부호(invert + 레벨 게이트 적용). 2024 오신호 방어 포함."""
    raw = _direction(s, ind.get("transform", ""))
    eff = -raw if ind.get("invert") else raw
    if ind.get("gate_inverted_curve"):          # 금리차 역전(level<0) 중 +기여 차단
        eff = eff.where(s >= 0, eff.clip(upper=0))
    low = ind.get("gate_low_unemployment")      # 낮은 실업률의 악화 기여 반감
    if low is not None:
        eff = eff.mask((s < low) & (eff < 0), eff * 0.5)
    return eff


def _load_monthly(session) -> dict[str, pd.Series]:
    """지표별 월말 시계열 로드."""
    rows = session.execute(
        select(MacroSeries.series_id, MacroSeries.obs_date, MacroSeries.value)
    ).all()
    out: dict[str, pd.Series] = {}
    df = pd.DataFrame(rows, columns=["sid", "d", "v"])
    if df.empty:
        return out
    df["d"] = pd.to_datetime(df["d"])
    for sid, g in df.groupby("sid"):
        s = g.set_index("d")["v"].sort_index()
        s = s.resample("ME").last()  # 월말
        out[sid] = s
    return out


def _direction(s: pd.Series, transform: str) -> pd.Series:
    """지표 시계열 → 월별 방향 부호(+1/0/-1)."""
    if transform == "yoy":
        d = s - s.shift(12)
    elif transform == "3m_ma_slope":
        ma = s.rolling(3, min_periods=2).mean()
        d = ma - ma.shift(3)
    elif transform == "12m_ma_slope":
        ma = s.rolling(12, min_periods=6).mean()
        d = ma - ma.shift(3)
    else:  # 기타: 1개월 변화
        d = s.diff()
    return np.sign(d)


def classify_history(monthly: dict | None = None) -> pd.DataFrame:
    """월별 국면 타임라인. index=월말, cols=[L,C,Lag,regime,confidence,provisional]."""
    cfg = load_indicators()
    inds = cfg["indicators"]
    if monthly is None:  # 기본: DB 최신(개정) 데이터. PIT는 발표시점 monthly 를 주입.
        with SessionLocal() as session:
            monthly = _load_monthly(session)

    # 지표별 경기 기여(invert + 레벨 게이트 적용)
    dir_signed: dict[str, tuple[pd.Series, str, float]] = {}
    for ind in inds:
        sid = ind["id"]
        if ind.get("axis") not in AXES:  # trigger 등 비-DI 지표는 확산지수에서 제외(수집만)
            continue
        if sid not in monthly:
            continue
        eff = _contribution(monthly[sid], ind)
        dir_signed[sid] = (eff, ind["axis"], ind.get("weight", 1.0))

    if not dir_signed:
        return pd.DataFrame()

    full_idx = pd.DatetimeIndex(sorted(set().union(*[s.index for s, _, _ in dir_signed.values()])))

    # 축별 확산지수(가중 평균 부호)
    axis_di = {ax: pd.Series(0.0, index=full_idx) for ax in AXES}
    axis_w = {ax: pd.Series(0.0, index=full_idx) for ax in AXES}
    for sid, (sign, ax, w) in dir_signed.items():
        s = sign.reindex(full_idx)
        mask = s.notna()
        axis_di[ax] = axis_di[ax].add((s.fillna(0) * w).where(mask, 0), fill_value=0)
        axis_w[ax] = axis_w[ax].add(pd.Series(np.where(mask, w, 0.0), index=full_idx), fill_value=0)

    di = {}
    for ax in AXES:
        di[ax] = (axis_di[ax] / axis_w[ax].replace(0, np.nan))

    df = pd.DataFrame({"L": di["leading"], "C": di["coincident"], "Lag": di["lagging"]})
    df = df.dropna(how="all")

    regimes, confs = [], []
    for _, row in df.iterrows():
        if row[["L", "C", "Lag"]].isna().any():
            regimes.append(np.nan); confs.append(np.nan); continue
        r, c, _, _ = _match(row["L"], row["C"], row["Lag"])  # 연속 DI + softmax
        regimes.append(r); confs.append(c)

    df["regime"] = regimes
    df["confidence"] = confs
    # 지속성 필터(§2.4): 새 국면이 N개월 연속 유지돼야 확정 전이 → 휘프소 방어
    df["regime_s"] = _smooth(regimes, n=3)
    reg = df["regime"]
    df["provisional"] = (reg != reg.shift(1)) | (reg != reg.shift(2))
    return df.round(2)


def provisional_tail() -> list[dict]:
    """확정 월 이후 '진행 중' 월의 잠정 국면(선행 나우캐스트).

    동행·후행 월간(고용·생산·물가)이 아직 미발표라 확정 불가한 최신 월들에 대해,
    선행축(주가·금리·심리)은 이미 값이 있으므로 → 동행·후행을 마지막 확정월 값으로
    carry-forward 후 4국면 매칭. 히트맵에 '잠정'으로만 표기(확정과 구분).
    """
    df = classify_history()
    if df.empty:
        return []
    conf = df.dropna(subset=["regime"])
    if conf.empty:
        return []
    last_idx = conf.index[-1]
    last = conf.iloc[-1]
    tail = df[df.index > last_idx]
    out = []
    for idx, row in tail.iterrows():
        L = row["L"]
        if pd.isna(L):  # 선행조차 없으면 나우캐스트 불가
            continue
        C = row["C"] if not pd.isna(row["C"]) else last["C"]
        Lag = row["Lag"] if not pd.isna(row["Lag"]) else last["Lag"]
        r, c, _, _ = _match(float(L), float(C), float(Lag))
        out.append({"d": idx.date().isoformat(), "regime": r,
                    "confidence": round(float(c), 2),
                    "L": round(float(L), 2),
                    "C_carry": bool(pd.isna(row["C"])), "Lag_carry": bool(pd.isna(row["Lag"]))})
    return out


def _smooth(regimes: list, n: int = 3, n_fast: int = 2, fast=("recession",)) -> list:
    """비대칭 지속성 평활(§2.4): 침체(방어)는 n_fast 개월에 빠르게 확정, 나머지는 n 개월.

    대칭 n=3 은 짧고 들쭉날쭉한 침체(2001)를 놓침 → 방어 신호만 빠르게 켜 recall 보강.
    """
    out, confirmed, run, prev = [], None, 0, None
    for r in regimes:
        if isinstance(r, float):  # NaN
            out.append(confirmed); continue
        run = run + 1 if r == prev else 1
        prev = r
        need = n_fast if r in fast else n
        if confirmed is None or (run >= need and r != confirmed):
            confirmed = r
        out.append(confirmed)
    return out


def _recession_trigger(session) -> dict:
    """침체 경보 삼중화: 실업률 연속상승 OR HY스프레드 급확대 OR Sahm Rule(≥0.5) 발동."""
    monthly = _load_monthly(session)
    s = monthly.get("unrate")
    hy = monthly.get("hy_spread")
    out = {"alert": False, "unemp_alert": False, "hy_alert": False, "detail": ""}
    parts = []

    if s is not None and len(s) >= 3:
        te = session.execute(
            select(TEHeadline).where(TEHeadline.indicator_id == "unrate")
            .order_by(TEHeadline.captured_date.desc())
        ).scalars().first()
        last, prev = s.iloc[-1], s.iloc[-3]
        rising = last > prev
        fc0 = None
        if te and te.forecast:
            try:
                fc0 = json.loads(te.forecast)[0]
            except (json.JSONDecodeError, IndexError):
                fc0 = None
        fc_rising = (fc0 is not None and fc0 > last)
        out["unemp_alert"] = bool(rising and fc_rising)
        parts.append(f"실업률 {last:.2f}(2M전 {prev:.2f},{'상승' if rising else '안정'})/"
                     f"Forecast {fc0}({'상승' if fc_rising else '안정'})")

    if hy is not None and len(hy) >= 13:
        hy_last = hy.iloc[-1]
        hy_avg = hy.iloc[-13:-1].mean()  # 직전 12개월 평균
        out["hy_alert"] = bool(hy_last > hy_avg * 1.25)  # 12M평균 25%↑ = 신용경색
        parts.append(f"HY스프레드 {hy_last:.2f}(12M평균 {hy_avg:.2f},"
                     f"{'급확대⚠' if out['hy_alert'] else '안정'})")

    sahm = monthly.get("sahm")  # Sahm Rule 실시간: ≥0.5 = 침체 시작 신호(검증된 실시간 룰)
    out["sahm_alert"] = False
    if sahm is not None and len(sahm) >= 1:
        sahm_last = sahm.dropna().iloc[-1] if not sahm.dropna().empty else None
        if sahm_last is not None:
            out["sahm_alert"] = bool(sahm_last >= 0.5)
            parts.append(f"Sahm {sahm_last:.2f}({'발동⚠' if out['sahm_alert'] else '정상'})")

    out["alert"] = out["unemp_alert"] or out["hy_alert"] or out["sahm_alert"]
    out["detail"] = " / ".join(parts)
    return out


def allocation_state(raw: list, smoothed: list, signal: str) -> dict:
    """비중에 쓰는 국면(백테스트와 동일한 확정 국면)과, 최신 신호가 확정까지 온 정도.

    raw·smoothed = 완결된 월의 원판정/확정 국면, signal = 최신 가용 데이터의 판정."""
    alloc = (smoothed[-1] if smoothed else None) or "transition"
    run = 0
    for r in reversed(raw):
        if r != signal:
            break
        run += 1
    return {"alloc_regime": alloc, "alloc_regime_kr": KOR.get(alloc, alloc),
            "pending": signal != alloc, "signal_months": run,
            "confirm_months": 2 if signal == "recession" else 3}


def current_regime() -> dict:
    """최신 국면 + 근거 + 침체 트리거. 판정/신뢰도는 explain_current(최신 가용 데이터) 기준으로 통일."""
    ex = explain_current()
    if not ex:
        return {"error": "데이터 없음 — 먼저 수집(collect) 실행"}
    hist = classify_history().dropna(subset=["regime"])
    last = hist.iloc[-1] if not hist.empty else None
    with SessionLocal() as session:
        trig = _recession_trigger(session)
    return {
        "as_of": hist.index[-1].date().isoformat() if last is not None else "",
        "regime": ex["regime"],
        "regime_kr": ex["regime_kr"],
        "confidence": ex["confidence"],
        "provisional": bool(last["provisional"]) if last is not None else True,
        # 권고 비중은 raw 판정이 아니라 백테스트가 쓰는 확정 국면(regime_s)을 따른다
        **allocation_state(list(hist["regime"]), list(hist["regime_s"]), ex["regime"]),
        "scores": ex["di"],  # {leading, coincident, lagging}
        "recession_trigger": trig,
    }


def persist_history() -> int:
    """국면 타임라인을 regime_snapshot 테이블에 저장(상위 API/대시보드용)."""
    from sqlalchemy import delete
    from .models import RegimeSnapshot
    hist = classify_history().dropna(subset=["regime"])
    if hist.empty:
        return 0
    with SessionLocal() as session:
        session.execute(delete(RegimeSnapshot))
        for idx, row in hist.iterrows():
            session.add(RegimeSnapshot(
                obs_date=idx.date(),
                leading_score=float(row["L"]), coincident_score=float(row["C"]),
                lagging_score=float(row["Lag"]), regime=row["regime_s"],
                confidence=float(row["confidence"]), is_provisional=bool(row["provisional"]),
                detail=f"raw={row['regime']}",
            ))
        session.commit()
    return len(hist)


def explain_current() -> dict:
    """현재 국면 판정 근거: 지표별 방향 → 축 확산지수 → 4국면 거리매칭."""
    cfg = load_indicators()
    with SessionLocal() as session:
        monthly = _load_monthly(session)
    if not monthly:
        return {}

    axis_num = {a: 0.0 for a in AXES}
    axis_den = {a: 0.0 for a in AXES}
    per = []
    for ind in cfg["indicators"]:
        sid = ind["id"]
        if ind.get("axis") not in AXES:  # trigger 등 비-DI 지표 제외(수집만)
            continue
        if sid not in monthly:
            continue
        raw = _direction(monthly[sid], ind.get("transform", "")).dropna()  # 값 방향(게이트 전)
        eff_s = _contribution(monthly[sid], ind).dropna()                  # 경기 기여(게이트 후)
        if raw.empty or eff_s.empty:
            continue
        raw_dir = int(raw.iloc[-1])
        eff_val = float(eff_s.iloc[-1])                  # ±1 또는 게이트로 ±0.5/0
        ungated = -raw_dir if ind.get("invert") else raw_dir
        w = ind.get("weight", 1.0)
        ax = ind["axis"]
        axis_num[ax] += eff_val * w
        axis_den[ax] += w
        per.append({
            "id": sid, "name": ind["name"], "axis": ax, "axis_kr": AXIS_KR.get(ax, ax),
            "cur": round(float(monthly[sid].dropna().iloc[-1]), 2),
            "raw_dir": raw_dir, "effect": int(np.sign(eff_val)), "weight": w,
            "gated": eff_val != ungated, "invert": bool(ind.get("invert")),
            "transform": ind.get("transform", ""),
        })

    di = {a: (axis_num[a] / axis_den[a] if axis_den[a] else 0.0) for a in AXES}
    lab = {a: (1 if di[a] > DI_THRESHOLD else -1 if di[a] < -DI_THRESHOLD else 0) for a in AXES}
    regime, conf, dists, probs = _match(di["leading"], di["coincident"], di["lagging"])
    return {
        "per": per, "di": di, "label": lab,
        "vec": (round(di["leading"], 2), round(di["coincident"], 2), round(di["lagging"], 2)),
        "dists": {r: round(d, 2) for r, d in dists.items()},
        "probs": {r: round(p, 2) for r, p in probs.items()},
        "regime": regime, "regime_kr": KOR.get(regime, regime), "confidence": conf,
    }


def switch_conditions(explain: dict, indicators: list[dict]) -> dict:
    """지표 방향이 지금과 반대로 돌면 최신 신호가 어떻게 바뀌는지.

    한 개만 바뀌어도 신호가 달라지는 지표(single)를 찾고, 없으면 두 개 조합(pairs)을 본다.
    게이트(금리차 역전·낮은 실업률)는 현재 레벨 그대로 적용한다."""
    cfg = {i["id"]: i for i in indicators}
    items = [p for p in explain["per"] if p["weight"] > 0]
    den = {a: sum(p["weight"] for p in items if p["axis"] == a) for a in AXES}

    def flipped(p):
        """(새 방향, 축 DI 변화). 방향이 0(횡보)이면 현재 판정에 불리한 쪽(수축)으로 본다."""
        ind = cfg[p["id"]]
        new = -p["raw_dir"] if p["raw_dir"] else (1 if p["invert"] else -1)

        def eff(raw):
            e = float(-raw if p["invert"] else raw)
            if ind.get("gate_inverted_curve") and p["cur"] < 0:
                e = min(e, 0.0)
            low = ind.get("gate_low_unemployment")
            if low is not None and p["cur"] < low and e < 0:
                e *= 0.5
            return e
        return new, (eff(new) - eff(p["raw_dir"])) * p["weight"] / den[p["axis"]]
    moves = [(p, *flipped(p)) for p in items]

    def outcome(ms):
        di = dict(explain["di"])
        for p, _, d in ms:
            di[p["axis"]] += d
        regime, conf, _, _ = _match(*(di[a] for a in AXES))
        return None if regime == explain["regime"] else {
            "items": [{"name": p["name"], "new_dir": new} for p, new, _ in ms],
            "regime": regime, "regime_kr": KOR[regime], "confidence": conf}
    single = [o for m in moves if (o := outcome([m]))]
    pairs = [] if single else [o for i, a in enumerate(moves) for b in moves[i + 1:] if (o := outcome([a, b]))]
    return {"single": single, "pairs": pairs, "total": len(items)}


# axis 한글 (report 와 공유)
AXIS_KR = {"leading": "선행", "coincident": "동행", "lagging": "후행"}


def evaluate(hist: pd.DataFrame | None = None) -> dict:
    """NBER 침체(FRED USREC) 정답 대비 정량 검증: precision/recall/F1·시차·휘프소율.

    hist 를 주입하면 그 타임라인으로 평가(PIT 발표시점 국면 검증에 사용)."""
    from .sources import fred
    if hist is None:
        hist = classify_history()
    hist = hist.dropna(subset=["regime"]).copy()
    if hist.empty:
        return {"error": "데이터 없음"}
    usrec = {(d.year, d.month): int(v) for d, v in fred.fetch("USREC", "2000-01-01")}

    tp = fp = fn = tn = 0
    for idx, row in hist.iterrows():
        key = (idx.year, idx.month)
        if key not in usrec:
            continue
        actual = usrec[key] == 1
        pred = row["regime_s"] == "recession"
        tp += actual and pred
        fp += pred and not actual
        fn += actual and not pred
        tn += not actual and not pred
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0

    # 휘프소율: 전월 대비 국면 변경 비율 (raw vs 평활)
    raw_chg = (hist["regime"] != hist["regime"].shift(1)).sum()
    sm_chg = (hist["regime_s"] != hist["regime_s"].shift(1)).sum()
    n = len(hist)

    # NBER 침체 에피소드별 시차(lead-lag): 우리 첫 침체판정 - NBER 개시 (음수=선행)
    months = sorted(usrec)
    episodes, in_rec = [], False
    for (y, m) in months:
        if usrec[(y, m)] == 1 and not in_rec:
            episodes.append((y, m)); in_rec = True
        elif usrec[(y, m)] == 0:
            in_rec = False
    pred_recession = {(i.year, i.month) for i, r in hist["regime_s"].items() if r == "recession"}

    def mnum(ym):
        return ym[0] * 12 + ym[1]
    lags = []
    for ep in episodes:
        cands = [p for p in pred_recession if abs(mnum(p) - mnum(ep)) <= 12]
        if cands:
            first = min(cands, key=mnum)
            lags.append({"nber": f"{ep[0]}-{ep[1]:02d}", "delta_m": mnum(first) - mnum(ep)})
        else:
            lags.append({"nber": f"{ep[0]}-{ep[1]:02d}", "delta_m": None})

    return {
        "precision": round(precision, 2), "recall": round(recall, 2), "f1": round(f1, 2),
        "tp": tp, "fp": fp, "fn": fn, "tn": tn, "months": n,
        "whipsaw_raw": round(raw_chg / n, 3), "whipsaw_smoothed": round(sm_chg / n, 3),
        "lead_lag": lags,
    }


def backtest_yearly() -> pd.DataFrame:
    """연도별 우세 국면 + 월별 시퀀스."""
    hist = classify_history().dropna(subset=["regime"])
    if hist.empty:
        return pd.DataFrame()
    hist = hist.copy()
    hist["year"] = hist.index.year
    sym = {"recovery": "회", "growth": "성", "slowdown": "둔", "recession": "침", "transition": "·"}
    rows = []
    for yr, g in hist.groupby("year"):
        dominant = g["regime_s"].mode().iloc[0]
        seq_s = "".join(sym.get(r, "?") for r in g["regime_s"])
        seq_raw = "".join(sym.get(r, "?") for r in g["regime"])
        rows.append({"year": yr, "확정국면": KOR.get(dominant, dominant),
                     "월별(확정)": seq_s, "월별(raw)": seq_raw})
    return pd.DataFrame(rows).set_index("year")
