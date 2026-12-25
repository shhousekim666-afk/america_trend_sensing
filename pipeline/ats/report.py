"""결과 시각화 — 탭형 자체 완결형 HTML 대시보드 (DB만 읽음).

탭1 대시보드: 현재 국면 + 3축 DI + 국면 히트맵 + TE 현재값 + 권고 비중
탭2 지표:    선행/동행/후행 전 지표 차트 + 현재값 + 의미 설명
탭3 검증:    발표시점 기준 성과 + 실행 가이드 + 백테스트
탭4 참고:    섹터·종목(권고 비중과 무관)
탭5 설명:    국면 센싱 원리 + 4국면별 의미·투자 + 영상 슬라이드 이미지
"""

import base64
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import pandas as pd
from sqlalchemy import func, select

from .collect import CHART_DIR
from .config import ROOT_DIR, load_indicators, load_universe
from .db import SessionLocal
from .models import (IndicatorMeta, MacroSeries, MarketPrice, Recommendation,
                     RegimeSnapshot, SP500Constituent, TEHeadline)
from .regime import KOR, _load_monthly, classify_history, current_regime, evaluate, explain_current, provisional_tail, switch_conditions
from .macro_risk import CPI_HIGH, RATE_JUMP, current_risk, evidence
from .pit import run_pit
from .strategy import backtest_strategy

GICS_KR = {"Information Technology": "정보기술", "Communication Services": "커뮤니케이션",
           "Consumer Discretionary": "자유소비재", "Consumer Staples": "필수소비재",
           "Financials": "금융", "Industrials": "산업재", "Energy": "에너지",
           "Materials": "소재", "Health Care": "헬스케어", "Utilities": "유틸리티",
           "Real Estate": "리츠/부동산"}

def _rsi_chip(rsi):
    """RSI(14) 상시 표기 배지 — 강도별 색상. 제외는 안 하되 과열/모멘텀을 한눈에.
    ≥70 과매수(빨강)·55~70 강세(초록)·45~55 중립(회색)·<45 약세(파랑). 단타 참고용."""
    if rsi is None:
        return '<span class="rsi" style="color:#9ca3af">–</span>'
    if rsi >= 70:
        c, lab = "#ef4444", "과매수"
    elif rsi >= 55:
        c, lab = "#22c55e", "강세"
    elif rsi >= 45:
        c, lab = "#9ca3af", "중립"
    else:
        c, lab = "#3b82f6", "약세"
    return (f'<span class="rsi" style="color:{c};border:1px solid {c}55;background:{c}18" '
            f'title="RSI(14) {rsi} · {lab}">{rsi:g}</span>')


REGIME_COLOR = {"recovery": "#3b82f6", "growth": "#22c55e", "slowdown": "#f59e0b",
                "recession": "#ef4444", "transition": "#9ca3af"}
SYM = {"recovery": "회", "growth": "성", "slowdown": "둔", "recession": "침", "transition": "·"}
AXIS_KR = {"leading": "선행", "coincident": "동행", "lagging": "후행"}
AXIS_COLOR = {"leading": "#3b82f6", "coincident": "#22c55e", "lagging": "#f59e0b"}
_6M = 126

# 지표별 의미 설명 (무엇 / 임계 의미)
EXPLAIN = {
    "sp500": "주가는 경기를 6~9개월 선행. 12개월 이동평균 위 + 우상향이면 확장 기대, 추세 이탈 시 경계.",
    "pmi_mfg": "구매관리자지수. 50 기준선 — 이상이면 제조업 확장, 미만이면 위축. 55↑은 강한 확장.",
    "new_orders": "제조업 신규주문(총 공장주문, TE factory-orders 동일). 향후 생산의 씨앗 → 선행. 차트는 전월比%.",
    "umcsent": "소비자심리지수. 소비 의향을 선반영. 상승 추세면 소비 확대 신호.",
    "t10y2y": "10년-2년 국채 금리차. 마이너스(역전)는 12~18개월 내 침체 경고. 플러스 전환은 회복 신호(역전 자체가 즉시 침체는 아님). ※역전 중엔 +기여 차단(게이트).",
    "hy_spread": "하이일드 신용스프레드(HY OAS). 위험채권 가산금리 — 확대=신용경색=경기악화로, 실업률보다 먼저 침체를 경고. 차트는 % 레벨(낮을수록 안정).",
    "initial_claims": "주간 신규 실업수당 청구. 추세적 증가=고용 악화 선행. 낮고 안정적이면 확장(증가가 악재라 부호 반전).",
    "indpro": "산업생산. 공장 실제 생산량으로 경기와 동행. 꼭지 찍고 하락 전환 시 둔화 진입.",
    "retail_sales": "소매판매(명목 Advance, TE retail-sales 동일). 실제 소비량=경기 동행. 차트는 전월比%.",
    "tcu": "설비가동률. 공장이 얼마나 풀가동인가. 높을수록 수요 강함(동행).",
    "payems": "비농업 고용자수. 일자리 증가=경기 확장 동행.",
    "gdp": "실질 GDP. 모든 활동의 최종 집계라 가장 늦게 확정되는 후행. 전년比 마이너스 전환이면 침체.",
    "unrate": "실업률(후행 핵심 앵커). 경기가 꺾인 뒤 가장 늦게 오름. 바닥에서 상승 전환 시작=침체 확정 신호. 통상 3.5~4%는 완전고용권, 저점 대비 빠른 상승이 위험.",
    "cpi": "소비자물가(CPI). 높으면 금리(밸류에이션 분모) 압박→주가 부담. 후행.",
    "wages": "시간당 평균임금. 실업률보다 더 늦는 최후행(영상). 핵심 지표 아님, 참고용.",
}


def _b64(path):
    try:
        return base64.b64encode(path.read_bytes()).decode()
    except OSError:
        return ""


CHART_UNIT = {"yoy": "% (전년比)", "mom": "% (전월比)", "change": " (전기증감)", "level": ""}


def _display_series(rows, freq, kind):
    """월말 기준 시계열을 TE 단위(yoy/mom/change/level)로 변환 → 최근 120개월(10년)."""
    s = pd.Series({pd.Timestamp(d): v for d, v in rows}).sort_index()
    s = s.resample("ME").last().ffill()  # 월말 통일(분기 GDP 등 ffill)
    if kind == "yoy":
        s = s.pct_change(12) * 100
    elif kind == "mom":
        s = s.pct_change(1) * 100
    elif kind == "change":
        s = s.diff(1)
    s = s.dropna()
    return [[d.date().isoformat(), round(float(v), 2)] for d, v in s.items()][-120:]


def _gather():
    reg = current_regime()
    uni = load_universe()
    cfg = load_indicators()
    order = {ind["id"]: i for i, ind in enumerate(cfg["indicators"])}
    chart_display = cfg.get("chart_display", {})
    freq_by = {ind["id"]: ind.get("freq", "monthly") for ind in cfg["indicators"]}

    with SessionLocal() as s:
        snaps = s.execute(select(RegimeSnapshot).order_by(RegimeSnapshot.obs_date)).scalars().all()
        last_rec_date = s.execute(select(func.max(Recommendation.obs_date))).scalar()
        recs = s.execute(
            select(Recommendation).where(Recommendation.obs_date == last_rec_date)
            .order_by(Recommendation.rank)
        ).scalars().all() if last_rec_date else []
        te = s.execute(select(TEHeadline).order_by(TEHeadline.captured_date.desc())).scalars().all()
        metas = {m.id: m for m in s.execute(select(IndicatorMeta)).scalars().all()}

        indicators = []
        for iid in sorted(order, key=order.get):
            meta = metas.get(iid)
            if not meta or meta.axis not in AXIS_KR:
                continue
            rows = s.execute(
                select(MacroSeries.obs_date, MacroSeries.value)
                .where(MacroSeries.series_id == iid).order_by(MacroSeries.obs_date)
            ).all()
            if not rows:
                continue
            kind = chart_display.get(iid, "level")  # TE 차트와 동일 단위로 표시
            series = _display_series([(r[0], r[1]) for r in rows], freq_by.get(iid, "monthly"), kind)
            indicators.append({
                "id": iid, "name": meta.name, "axis": meta.axis,
                "axis_kr": AXIS_KR.get(meta.axis, meta.axis),
                "cur": series[-1][1] if series else None,
                "latest_obs": rows[-1][0].isoformat() if rows else "—",
                "unit": CHART_UNIT.get(kind, ""),
                "explain": EXPLAIN.get(iid, ""), "series": series,
                "te_b64": _b64(CHART_DIR / f"{iid}.png"),  # TE 원본 차트
            })

        pb = uni["regime_playbook"].get(reg.get("alloc_regime", ""), {})
        sec_mom = {}
        for sym in pb.get("sector_etfs", []):
            closes = [r[0] for r in s.execute(
                select(MarketPrice.close).where(MarketPrice.symbol == sym).order_by(MarketPrice.obs_date)
            ).all()]
            if len(closes) > _6M:
                sec_mom[sym] = round((closes[-1] / closes[-1 - _6M] - 1) * 100, 1)

    timeline = [{"d": x.obs_date.isoformat(), "L": x.leading_score, "C": x.coincident_score,
                 "Lag": x.lagging_score, "r": x.regime} for x in snaps]
    rec_by = defaultdict(list)
    for r in recs:
        rec_by[r.layer].append({"symbol": r.symbol, "rank": r.rank, "rationale": r.rationale})

    # 개별종목 상세 = 추천(ticker) + 구성종목(종목명/세부업종) 조인 + 국면별 한줄설명
    with SessionLocal() as s2:
        cons = {c.symbol: c for c in s2.execute(select(SP500Constituent)).scalars().all()}
    stocks_detail = []
    for r in rec_by.get("ticker", []):
        sym = r["symbol"]
        c = cons.get(sym)
        gics = c.gics_sector if c else ""
        gkr = GICS_KR.get(gics, gics)
        detail = r["rationale"].split("] ", 1)[-1] if "] " in r["rationale"] else r["rationale"]
        name = c.name if c else r["rationale"].split(" [", 1)[0]
        sub = c.sub_industry if c else ""
        rsi_m = re.search(r"RSI\s([\d.]+)", detail)
        rsi_val = float(rsi_m.group(1)) if rsi_m else None
        metric = re.sub(r"\s·\sRSI\s[\d.]+", "", detail)  # RSI는 전용 컬럼으로 분리
        stocks_detail.append({"rank": r["rank"], "symbol": sym, "name": name,
                              "gics_kr": gkr, "sub": sub, "metric": metric, "rsi": rsi_val})
    te_list, seen = [], set()
    for t in te:
        if t.indicator_id in seen:
            continue
        seen.add(t.indicator_id)
        te_list.append({"id": t.indicator_id, "name": t.name, "value": t.latest_value,
                        "period": t.latest_period, "forecast": t.forecast})
    sectors = [{"symbol": k, "name": uni["sector_etfs"].get(k, ""), "mom": v}
               for k, v in sorted(sec_mom.items(), key=lambda x: x[1], reverse=True)]
    explain = explain_current()
    if explain:
        explain["switch"] = switch_conditions(explain, cfg["indicators"])
    # NBER 정답 데이터가 일시적으로 unavailable해도 전략 백테스트는 계속 표시한다.
    try:
        nber = evaluate()
    except Exception as exc:
        nber = {"error": f"NBER 검증 실패: {type(exc).__name__}"}
    try:
        strategy = backtest_strategy()
    except Exception as exc:
        strategy = {"error": f"전략 백테스트 실패: {type(exc).__name__}"}
    try:
        pit = run_pit()
    except Exception as exc:
        pit = {"error": f"PIT 검증 실행 실패: {type(exc).__name__}"}
    valid = {"nber": nber, "strategy": strategy, "pit": pit}
    with SessionLocal() as s3:
        monthly = _load_monthly(s3)
    reg["macro_risk"] = current_risk(monthly)
    hy = monthly.get("hy_spread")
    valid["hy_start"] = hy.first_valid_index().date().isoformat() if hy is not None else None
    try:  # 선행축에서 주가를 뺀 재계산 — 추세추종 의존도 공시용
        valid["no_price"] = backtest_strategy(
            hist=classify_history({k: v for k, v in monthly.items() if k != "sp500"}))
    except Exception as exc:
        valid["no_price"] = {"error": type(exc).__name__}
    valid["risk_evidence"] = evidence(monthly, strategy.get("curves"))
    return reg, timeline, rec_by, te_list, sectors, indicators, uni, stocks_detail, explain, valid


def _heatmap(timeline, provisional=None):
    by_year = defaultdict(lambda: ["" for _ in range(12)])
    prov = defaultdict(lambda: [False] * 12)
    for row in timeline:
        by_year[int(row["d"][:4])][int(row["d"][5:7]) - 1] = row["r"]
    for row in (provisional or []):
        y, m = int(row["d"][:4]), int(row["d"][5:7]) - 1
        by_year[y][m] = row["regime"]
        prov[y][m] = True
    head = "<tr><th>연도</th>" + "".join(f"<th>{m}</th>" for m in range(1, 13)) + "</tr>"
    body = ""
    for y in sorted(by_year):
        tds = ""
        for m, r in enumerate(by_year[y]):
            base = REGIME_COLOR.get(r, "#1f2937")
            if prov[y][m]:  # 잠정: 흐리게 + 점선 테두리 + '?' — 확정과 시각 구분
                tds += (f'<td class="prov" style="background:{base}44;border:1px dashed {base}" '
                        f'title="{KOR.get(r,"")} · 잠정(진행 중인 달)">{SYM.get(r,"")}?</td>')
            else:
                tds += (f'<td style="background:{base}" title="{KOR.get(r,"")}">{SYM.get(r,"")}</td>')
        body += f"<tr><td class='yr'>{y}</td>{tds}</tr>"
    return f"<div class='tbl-wrap'><table class='heat'>{head}{body}</table></div>"


def _portfolio(uni, regime):
    """권고 바스켓 = 백테스트가 읽는 regime_index_basket 그대로. 여기서 비중을 바꾸지 않는다."""
    basket = uni.get("regime_index_basket", {}).get(regime, {})
    if not basket:
        return "<p class='cap'>바스켓 데이터 없음</p>"
    safe = set(uni.get("safe_assets", []))
    names = uni.get("index_etfs", {})
    html = ["<table class='pf'>"]
    for title, cls, in_group in (("주식 ETF", "core", lambda s: s not in safe),
                                 ("안전자산", "safe", lambda s: s in safe)):
        rows = sorted(((s, w) for s, w in basket.items() if in_group(s)), key=lambda x: -x[1])
        if rows:
            html.append(f"<tr><th colspan='3' class='grp {cls}'>{title}</th></tr>")
            html += [f"<tr><td class='sym'>{s}</td><td>{names.get(s, '')}</td>"
                     f"<td class='wt'>{w:g}%</td></tr>" for s, w in rows]
    html.append("</table>")
    return "".join(html)


def _pit_pair(valid):
    """발표시점(PIT) 기준 (공격형, SPY) 성과. 검증이 없으면 (None, None)."""
    s = ((valid or {}).get("pit") or {}).get("pit_strategy") or {}
    b, spy = s.get("basket"), s.get("SPY_benchmark")
    ok = all(d and d.get(k) is not None for d in (b, spy) for k in ("cagr", "mdd", "sharpe"))
    return (b, spy) if ok else (None, None)


def _verdict(b, spy):
    """공격형 vs SPY 한 줄 판정 — 수치에서만 도출."""
    if not b or not spy:
        return "발표 당시 데이터 검증이 없어 SPY 대비 우위를 말할 수 없습니다."

    def cmp(x, y, better, worse):
        return better if x > y else worse if x < y else "같고"
    ret = cmp(b["cagr"], spy["cagr"], "높고", "낮고")
    dd = cmp(b["mdd"], spy["mdd"], "얕고", "깊고")
    sh = {"높고": "높습니다", "낮고": "낮습니다", "같고": "같습니다"}[
        cmp(b["sharpe"], spy["sharpe"], "높고", "낮고")]
    return f"SPY 보유보다 수익률은 {ret}, 최대낙폭은 {dd}, 위험 대비 수익(Sharpe)은 {sh}."


def _hy_note(hy_start, bt_start):
    """신용스프레드 이력이 백테스트보다 짧으면 그 사실을 밝힌다."""
    if not hy_start or not bt_start or hy_start[:7] <= bt_start[:7]:
        return ""
    y, m = int(hy_start[:4]), int(hy_start[5:7])
    return (f"신용스프레드(HY)는 제공처가 최근 3년치만 공개해 {y}년 {m}월부터만 반영됐습니다. "
            "그 전 성과는 이 지표 없이 판정한 결과입니다.")


def _fixed_note(b, fixed):
    """같은 평균 비중을 바꾸지 않았을 때와 비교 — 국면 전환이 값을 했는지."""
    if not b or not fixed:
        return ""
    ret = "낮았고" if b["cagr"] < fixed["cagr"] else "높았고" if b["cagr"] > fixed["cagr"] else "같았고"
    dd = "얕았습니다" if b["mdd"] > fixed["mdd"] else "깊었습니다" if b["mdd"] < fixed["mdd"] else "같았습니다"
    return (f"같은 평균 비중(주식 {fixed['equity_pct']}%)을 바꾸지 않고 유지한 것보다 수익률은 {ret}, 최대낙폭은 {dd}. "
            "평균 비중은 지나고 나서야 알 수 있는 값이라 참고용입니다.")


def _headline_perf(valid):
    """발표 당시 데이터 기준 성과를 맨 앞에, 개정 데이터 백테스트는 참고로 병기."""
    b, spy = _pit_pair(valid)
    fixed = (((valid or {}).get("pit") or {}).get("pit_strategy") or {}).get("fixed_mix")
    bt = (valid or {}).get("strategy") or {}
    rev = next((v for v in bt.get("variants", []) if v["key"] == "basket"), None)

    def row(label, d, style=""):
        if not d:
            return f"<tr{style}><td>{label}</td><td colspan='3'>검증 결과 없음</td></tr>"
        return (f"<tr{style}><td>{label}</td><td>{d['cagr']*100:.1f}%</td>"
                f"<td>{d['mdd']*100:.0f}%</td><td>{d['sharpe']:.2f}</td></tr>")
    rows = (row("<b>공격형 — 발표 당시 데이터 기준</b>", b, " style='color:#f59e0b'")
            + row("SPY 보유", spy or bt.get("benchmark"))
            + (row(f"같은 평균 비중 고정 <span class='sub'>주식 {fixed['equity_pct']}%, 국면 무시</span>", fixed) if fixed else "")
            + row("<span class='sub'>공격형 — 나중에 수정된 데이터 기준(참고)</span>", rev))
    extra = " ".join(x for x in (_fixed_note(b, fixed), _hy_note((valid or {}).get("hy_start"), "2006-01-31")) if x)
    return f"""
<div class="card" style="border-color:#f59e0b">
  <h4>이 비중을 따랐다면 — 과거 성과 {'(' + bt['period'] + ')' if bt.get('period') else ''}</h4>
  <p class="prose" style="margin:0 0 8px"><b>{_verdict(b, spy)}</b> {extra}</p>
  <div class="tbl-wrap"><table><tr><th>기준</th><th>연수익률</th><th>최대낙폭</th><th>Sharpe</th></tr>{rows}</table></div>
  <p class="note" style="margin-bottom:0">경제지표는 발표가 늦고 나중에 수정됩니다. 그때 실제로 알 수 있던 값만 쓴 결과가 현실에 가깝습니다. 화면의 최신 신호와 같은 규칙으로 계산합니다. 거래비용 편도 0.3% 반영, 세금·환율 미반영. 과거 성과는 미래를 보장하지 않습니다.</p>
</div>"""


def _equity(uni, regime):
    safe = set(uni.get("safe_assets", []))
    return sum(w for s, w in uni["regime_index_basket"].get(regime, {}).items() if s not in safe)


def _switch_card(explain, reg, uni):
    """무엇이 바뀌면 최신 신호가 바뀌는가, 그리고 그게 이어지면 비중이 어떻게 되는가."""
    sw = (explain or {}).get("switch")
    if not sw:
        return ""
    cur = explain["regime_kr"]
    found = sw["single"] or sw["pairs"]
    if sw["single"]:
        head = f"지표 {sw['total']}개 중 <b>{len(sw['single'])}개는 혼자 방향만 바뀌어도</b> 최신 신호가 ‘{cur}’에서 달라집니다."
    elif sw["pairs"]:
        head = f"지표 하나로는 바뀌지 않습니다. <b>두 개가 함께 바뀌면</b> ‘{cur}’에서 달라지는 조합이 {len(sw['pairs'])}가지 있습니다."
    else:
        head = f"지표 한두 개가 바뀌어도 최신 신호는 ‘{cur}’ 그대로입니다."
    groups = defaultdict(list)
    for o in found:
        groups[o["regime"]].append(" + ".join(
            f"{i['name']} {'상승' if i['new_dir'] > 0 else '하락'}" for i in o["items"]))
    alloc = reg["alloc_regime"]
    rows = ""
    for r in ("recovery", "growth", "slowdown", "recession", "transition"):
        if r not in groups:
            continue
        names = groups[r]
        cap = 8 if sw["single"] else 3
        shown = "<br>".join(names[:cap]) + (f"<br><span class='sub'>외 {len(names) - cap}가지</span>" if len(names) > cap else "")
        need = 2 if r == "recession" else 3
        now, then = _equity(uni, alloc), _equity(uni, r)
        effect = ("지금 비중 유지" if r == alloc else
                  f"{need}개월 이어지면 주식 {now}% → {then}%" if now != then else
                  f"{need}개월 이어지면 주식 {now}% 그대로, 구성만 변경")
        rows += (f"<tr><td>{shown}</td><td style='color:{REGIME_COLOR[r]};font-weight:700;white-space:nowrap'>{KOR[r]}</td>"
                 f"<td>{effect}</td></tr>")
    table = (f"<div class='tbl-wrap'><table><tr><th>추세가 이렇게 바뀌면</th><th>최신 신호</th><th>비중</th></tr>{rows}</table></div>"
             if rows else "")
    return f"""
<div class="card" style="margin-top:16px">
  <h4>무엇이 바뀌면 판정이 바뀌나</h4>
  <p class="prose" style="margin:0 0 8px">{head}</p>
  {table}
  <p class="note" style="margin-bottom:0">다른 지표는 지금 그대로라고 가정한 계산이며 예측이 아닙니다. 상승·하락은 하루 등락이 아니라 판정에 쓰는 3~12개월 추세의 방향입니다.</p>
</div>"""


def _dca_card(valid):
    """매달 적립하는 사람을 위한 첫 화면 답 — 결론은 수치에서 도출."""
    pit = ((valid or {}).get("pit") or {}).get("pit_dca") or {}
    rev = ((valid or {}).get("strategy") or {}).get("dca") or {}
    src, basis = (pit, "발표 당시 데이터") if pit.get("rows") else (rev, "나중에 수정된 데이터")
    by = {r["key"]: r for r in src.get("rows", [])}
    spy, b, mix = by.get("benchmark"), by.get("basket"), by.get("qqq_gld")
    if not spy or not b:
        return ""
    worse = b["multiple"] < spy["multiple"]
    msg = ("매달 같은 금액을 넣는다면, 국면에 따라 비중을 바꾸는 것보다 <b>SPY를 꾸준히 사는 쪽이 과거 결과가 나았습니다.</b>"
           if worse else "매달 같은 금액을 넣어도, 과거에는 국면에 따라 비중을 바꾼 쪽이 SPY만 산 것보다 나았습니다.")
    roll = src.get("rolling") or {}
    if roll:
        w, n = roll["wins"], roll["windows"]
        msg += (f" 시작 시점을 바꿔 {roll['years']}년씩 적립한 {n}번 중 공격형이 SPY를 앞선 것은 {w['basket']}번입니다.")

    def row(label, r):
        irr = f"{r['irr']*100:.1f}%" if r.get("irr") is not None else "—"
        return f"<tr><td>{label}</td><td>{r['multiple']:.1f}배</td><td>{irr}</td><td>{r['mdd']*100:.0f}%</td></tr>"
    rows = row("SPY만 적립", spy) + row(f"공격형(국면 따라 변경) <span class='sub'>{basis}</span>", b)
    if mix:
        rows += row("QQQ 75% + 금 25%", mix)
    return f"""
<div class="card" style="margin-top:16px">
  <h4>매달 적립한다면</h4>
  <p class="prose" style="margin:0 0 8px">{msg}</p>
  <div class="tbl-wrap"><table><tr><th>2006년부터 매달 적립</th><th>납입액 대비</th><th>연환산</th><th>평가액 최대낙폭</th></tr>{rows}</table></div>
  <p class="note" style="margin-bottom:0">QQQ와 금은 이 기간에 유난히 많이 오른 자산이라, 결과를 알고 고른 셈입니다. 앞으로도 앞선다고 기대할 근거로 쓰지 마세요. 세금·환율 미반영. 자세한 비교는 검증 탭에 있습니다.</p>
</div>"""


RISK_COLOR = {"warn": "#ef4444", "watch": "#f59e0b", "ok": "#22c55e", "unknown": "#9ca3af"}


def _signed(x):
    """부호 있는 %. 반올림해 0이면 부호를 떼어 -0.0% 를 막는다."""
    v = round(x * 100, 1)
    return f"{v:+.1f}%" if v else "0.0%"


def _risk_facts(risk):
    """경고 판단에 쓴 실제 값 — 물가와 금리."""
    if risk["cpi"] is None:
        cpi = "물가 데이터를 가져오지 못했습니다."
    else:
        move = "6개월 전보다 높음" if risk["cpi_up"] else "6개월 전보다 높지 않음"
        cpi = f"소비자물가 {risk['cpi_month']}월 전년 대비 <b>{risk['cpi']:.1f}%</b> (6개월 전 {risk['cpi_prev']:.1f}%, {move})"
    if risk["t10"] is None:
        rate = "10년물 국채금리 데이터를 가져오지 못했습니다."
    else:
        rate = (f"10년물 국채금리 <b>{risk['t10']:.2f}%</b> (1년 전 대비 {risk['t10_chg']:+.2f}%p"
                f"{', 급등' if risk['rate_jump'] else ''})")
    return cpi, rate


def _risk_card(risk, rows):
    """첫 화면의 물가·금리 위험 카드."""
    level, c = risk["level"], RISK_COLOR[risk["level"]]
    cpi, rate = _risk_facts(risk)
    if level == "warn":
        msg = "물가가 높고 더 오르는 중입니다. 과거 이런 때 주식의 이후 1년 성과가 평소보다 나빴습니다."
    elif level == "watch":
        why = []
        if risk["cpi_high"]:
            why.append("물가가 높지만 6개월 전보다 더 오르지는 않았습니다")
        if risk["rate_jump"]:
            why.append("장기금리가 1년 새 크게 올랐습니다")
        msg = ". ".join(why) + ". 물가가 다시 오르면 경고로 바뀝니다."
    elif level == "ok":
        msg = "물가와 금리 모두 경고 기준에 들지 않습니다."
    else:
        msg = "데이터가 부족해 판단하지 않습니다. 정상이라는 뜻이 아닙니다."
    by = {x["key"]: x for x in rows or []}
    w, o = (by.get(k, {}).get("spx") for k in ("warn", "other"))
    hist = (f" 2000년 이후 물가 경고가 켜진 뒤 1년간 S&amp;P500은 평균 {_signed(w['mean'])}, "
            f"그 밖의 때는 {_signed(o['mean'])}였습니다." if w and o else "")
    return f"""
<div class="card" style="border-color:{c};margin-top:16px">
  <h4>물가·금리 위험 <span style="color:{c}">· {risk['label']}</span></h4>
  <p class="prose" style="margin:0 0 6px">{msg}</p>
  <p class="cap" style="margin:0">{cpi}<br>{rate}</p>
  <p class="note" style="margin-bottom:0">경고 기준: 물가 {CPI_HIGH:g}% 이상이면서 6개월 전보다 높을 때. 금리는 1년 새 {RATE_JUMP:g}%p 이상 오르면 주의.{hist} <b>이 경고는 위 비중을 자동으로 바꾸지 않습니다.</b> 국면 판정이 물가 위험을 잡지 못해 따로 보여주는 신호입니다.</p>
</div>"""


def _risk_evidence_card(rows):
    """검증 탭: 물가 경고가 실제로 쓸모 있었는지."""
    if not rows:
        return ""

    def cell(d):
        return (f"<td>{_signed(d['mean'])}</td><td>{d['loss']*100:.0f}%</td>" if d else "<td>—</td><td>—</td>")
    name = {"warn": "물가 경고가 켜진 때", "other": "그 밖의 때"}
    body = "".join(
        f"<tr><td>{name[x['key']]}</td><td>{x['spx']['months'] if x['spx'] else 0}개월 · {x['episodes']}차례</td>"
        f"{cell(x['spx'])}{cell(x['basket'])}</tr>" for x in rows)
    return f"""
<div class="card"><h4>물가 경고 검증 — 경고 뒤 1년은 어땠나 (2000~)</h4>
  <div class="tbl-wrap"><table><tr><th>상태</th><th>기간</th><th>S&amp;P500 평균</th><th>손실 비율</th><th>공격형 평균</th><th>손실 비율</th></tr>{body}</table></div>
  <p class="note" style="margin-bottom:0">매달 그 시점에 발표돼 있던 물가로 판정한 뒤 이후 12개월 수익률을 쟀습니다. S&amp;P500은 배당 제외, 공격형은 2006년 이후이며 나중에 수정된 데이터 기준입니다. 12개월 구간이 서로 겹치고 경고가 몇 시기에 몰려 있어, 확률이 아니라 경향으로만 보세요. 금리 급등은 과거에 그것만으로 이후 주식 성과가 나쁘지 않아 '경고'가 아닌 '주의'로만 표시합니다.</p>
</div>"""


def _months_kr(n):
    return f"월말 판정 {n}개월째" if n else "이번 달 처음, 월말 판정 전"


def _allocation_note(reg):
    """확정 국면(비중)과 최신 신호가 다를 때의 안내."""
    alloc, sig = reg["alloc_regime_kr"], reg["regime_kr"]
    if not reg.get("pending"):
        return f"최신 지표도 확정 국면과 같은 ‘{alloc}’입니다."
    return (f"최신 지표는 <b style='color:#f59e0b'>‘{sig}’</b>입니다"
            f"({_months_kr(reg['signal_months'])}). {reg['confirm_months']}개월 이어지기 전까지 "
            f"비중은 백테스트와 똑같이 <b>{alloc}</b> 기준을 유지합니다.")


AXIS_NOTE = {
    "leading": "주가·심리·금리차처럼 경기보다 먼저 움직임. 가장 먼저 꺾인다.",
    "coincident": "산업생산·소비처럼 경기와 함께 움직임. 실물 현황.",
    "lagging": "GDP·실업률처럼 경기 전환을 가장 늦게 확정. 침체 확정 앵커.",
}


def _indicator_cards(indicators, eff_by_id):
    by_axis = defaultdict(list)
    for ind in indicators:
        by_axis[ind["axis"]].append(ind)
    html = ""
    for axis in ("leading", "coincident", "lagging"):
        items = by_axis.get(axis, [])
        if not items:
            continue
        col = AXIS_COLOR[axis]
        html += (f'<h3 style="color:{col};margin-top:26px">{AXIS_KR[axis]}지표 · {len(items)}개</h3>'
                 f'<p class="cap">{AXIS_NOTE[axis]} <b>해석</b>: 각 지표의 12·3개월 추세 방향 → ▲확장/▼수축 기여로 환산해 이 축의 확산지수에 합산.</p>')
        html += '<div class="igrid">'
        for ind in items:
            e = eff_by_id.get(ind["id"], {})
            eff = e.get("effect", 0)
            ec = EFFECT_COL.get(eff, "#9ca3af")
            inv = " · 값↑=수축(반전지표)" if e.get("invert") else ""
            badge = (f'<span class="dirb" style="background:{ec}22;color:{ec};border-color:{ec}55">'
                     f'{DIR_ARROW.get(eff,"")} {EFFECT_KR.get(eff,"")}</span>')
            te_img = (f'<details class="teimg"><summary>TE 원본 차트</summary>'
                      f'<img src="data:image/png;base64,{ind["te_b64"]}" alt="{ind["name"]} Trading Economics 원본 차트" loading="lazy"/></details>') if ind.get("te_b64") else ""
            html += (
                f'<div class="card"><div class="ihead">'
                f'<b>{ind["name"]}</b><span class="badge" style="background:{col}33;color:{col}">{ind["axis_kr"]}</span></div>'
                f'<div class="icur">현재 <b>{ind["cur"]}{ind.get("unit","")}</b> {badge} '
                f'<span class="sub">· 관측일 {ind.get("latest_obs", "—")}</span></div>'
                f'{_canvas("c_" + ind["id"], ind["name"] + " 최근 10년 추이. 현재 " + str(ind["cur"]) + ind.get("unit", ""), "small")}'
                f'<p class="iexp">{ind["explain"]}<span style="color:{ec}"> ▶ 지금: 값 {DIR_KR.get(e.get("raw_dir",0),"")} → {EFFECT_KR.get(eff,"")}{inv}</span></p>'
                f'{te_img}</div>'
            )
        html += "</div>"
    return html


def _regime_cards(uni):
    pb = uni["regime_playbook"]
    order = ["recovery", "growth", "slowdown", "recession"]
    html = '<div class="rgrid">'
    for k in order:
        p = pb[k]
        c = REGIME_COLOR[k]
        secs = " · ".join(p.get("sectors_kr", []))
        etfs = ", ".join(p.get("sector_etfs", []))
        ex = ", ".join(p.get("examples", []))
        html += (
            f'<div class="card rcard" style="border-color:{c}">'
            f'<h4 style="color:{c}">{p["label"]} ({k})</h4>'
            f'<div class="rrow"><span>스탠스</span>{p.get("stance","")}</div>'
            f'<div class="rrow"><span>지역</span>{p.get("region","")}</div>'
            f'<div class="rrow"><span>지수</span>{", ".join(p.get("index_pref",[]))} — {p.get("index_note","")}</div>'
            f'<div class="rrow"><span>스타일</span>{p.get("style","")}</div>'
            f'<div class="rrow"><span>통화</span>{p.get("currency","")}</div>'
            f'<div class="rrow"><span>유리 업종</span>{secs}</div>'
            f'<div class="rrow"><span>섹터 ETF</span>{etfs}</div>'
            f'<div class="rrow"><span>예시</span>{ex}</div>'
            + (f'<div class="rrow alert"><span>매도 트리거</span>{p.get("exit_trigger","")}</div>' if p.get("exit_trigger") else "")
            + "</div>"
        )
    html += "</div>"
    return html


DIR_ARROW = {1: "▲", 0: "▬", -1: "▼"}
DIR_KR = {1: "상승", 0: "횡보", -1: "하락"}
EFFECT_KR = {1: "확장 기여", 0: "중립", -1: "수축 기여"}
EFFECT_COL = {1: "#22c55e", 0: "#9ca3af", -1: "#ef4444"}


def _basis_panel(explain, reg):
    """판정 근거 패널: 지표 방향 → 축 DI → 4국면 거리매칭."""
    if not explain:
        return ""
    per = defaultdict(list)
    for p in explain["per"]:
        per[p["axis"]].append(p)
    axis_blocks = ""
    for ax in ("leading", "coincident", "lagging"):
        items = per.get(ax, [])
        di = explain["di"].get(ax)
        lab = explain["label"].get(ax)
        labtxt = {1: "확장(↑)", 0: "혼조(→)", -1: "수축(↓)"}.get(lab, "")
        col = AXIS_COLOR[ax]
        chips = ""
        for p in items:
            ec = EFFECT_COL[p["effect"]]
            gate = ' <span style="color:#9ca3af">게이트</span>' if p.get("gated") else ""
            chips += (f'<span class="chip" style="border-color:{ec}55">'
                      f'{p["name"]} <b style="color:{ec}">{DIR_ARROW[p["effect"]]}</b>{gate}</span>')
        axis_blocks += (
            f'<div class="axisrow"><div class="axhd" style="color:{col}">'
            f'{AXIS_KR[ax]} <b>DI {di:+.2f}</b> → {labtxt}</div>'
            f'<div class="chips">{chips}</div></div>'
        )
    # 국면 확률(softmax)
    probs = explain.get("probs", {})
    prob_html = ""
    for r in ["recovery", "growth", "slowdown", "recession"]:
        p = probs.get(r, 0) * 100
        on = (r == explain["regime"])
        c = REGIME_COLOR[r]
        prob_html += (f'<span class="dist {"on" if on else ""}" style="border-color:{c};'
                      f'{"background:"+c+"22" if on else ""}">{KOR[r]} {p:.0f}%{" ✓" if on else ""}</span>')
    v = explain["vec"]
    return f"""
<div class="card basis">
  <h4>왜 "{explain['regime_kr']}" 인가 — 판정 근거</h4>
  <p class="cap">각 지표의 <b>경기 기여 방향</b>(▲확장 / ▼수축, 실업률·실업청구·신용스프레드는 값이 올라도 ▼)을 가중 평균해 축별 <b>확산지수(DI, -1~+1)</b>를 만들고, (선행·동행·후행) 연속벡터를 4국면 원형과 거리 비교 → softmax 확률로 환산해 판정.</p>
  {axis_blocks}
  <div class="vecline">현재 DI 벡터 (선행 {v[0]:+.2f}, 동행 {v[1]:+.2f}, 후행 {v[2]:+.2f}) →
    {prob_html}</div>
  <p class="cap">최상위 확률이 신뢰도(={reg.get('confidence')}). 1·2위 확률차가 작으면 전환(중립). 침체(방어)는 2개월·그 외 국면은 3개월 지속 시 '확정'.</p>
</div>"""


ARCHETYPES_DISP = {  # 영상 34p: 4국면 × (선행,동행,후행) 방향 + 위험자산 대응
    "recovery":  {"vec": (1, 0, -1),  "kr": ("반등", "바닥", "하락"), "act": "위험자산 선호(매수 시작)"},
    "growth":    {"vec": (1, 1, 1),   "kr": ("상승", "상승", "상승"), "act": "위험자산 수익실현 준비"},
    "slowdown":  {"vec": (-1, 0, 1),  "kr": ("하락", "전환", "상승"), "act": "위험자산 분할 매수"},
    "recession": {"vec": (-1, -1, -1),"kr": ("하락", "하락", "하락"), "act": "위험자산 포지션 정리 완료"},
}
_ARW = {1: ("↑", "#22c55e"), 0: ("→", "#9ca3af"), -1: ("↓", "#ef4444")}


def _sign(x, th=0.2):
    return 1 if x > th else (-1 if x < -th else 0)


def _regime_matrix(explain, reg):
    """영상 4국면 방향 매트릭스 + 현재 실측 DI 부호 비교 → 판정이 옳은지 사용자가 직접 확인."""
    if not explain:
        return ""
    vec = explain["vec"]
    cur = explain["regime"]
    cur_sign = tuple(_sign(v) for v in vec)
    rows = ""
    for k in ("recovery", "growth", "slowdown", "recession"):
        d = ARCHETYPES_DISP[k]
        c = REGIME_COLOR[k]
        on = k == cur
        cells = ""
        for i in range(3):
            arw, ac = _ARW[d["vec"][i]]
            hit = on and cur_sign[i] == d["vec"][i]
            mark = ' <span style="color:#22c55e">✓</span>' if hit else ""
            cells += f'<td style="color:{ac}">{arw} {d["kr"][i]}{mark}</td>'
        rows += (f'<tr style="{"background:"+c+"22" if on else ""}">'
                 f'<td style="color:{c};font-weight:700;white-space:nowrap">{KOR[k]}{" ★현재" if on else ""}</td>'
                 f'{cells}<td class="sub">{d["act"]}</td></tr>')
    # 현재 실측 행
    cur_cells = ""
    for v in vec:
        s = _sign(v)
        arw, ac = _ARW[s]
        cur_cells += f'<td style="color:{ac};font-weight:700">{arw} {v:+.2f}</td>'
    match = sum(1 for i in range(3) if cur_sign[i] == ARCHETYPES_DISP[cur]["vec"][i])
    cc = REGIME_COLOR[cur]
    return f"""
<div class="card" style="margin-top:14px">
  <h4>국면 판정표 — 현재 데이터가 "{explain['regime_kr']}"와 맞는가</h4>
  <p class="cap">NH투자증권 4국면 프레임(영상 34p): 국면마다 선행·동행·후행의 <b>방향 조합</b>이 정해져 있다. 맨 아래 <b>현재 실측 DI</b> 부호를 위 4국면과 대조하면 지금이 어느 국면인지 눈으로 확인된다. ✓ = 현재 부호가 그 국면 원형과 일치하는 축.</p>
  <div class="tbl-wrap"><table>
   <tr><th>국면</th><th>선행</th><th>동행</th><th>후행</th><th>위험자산 대응</th></tr>
   {rows}
   <tr style="border-top:2px solid {cc}">
     <td style="font-weight:700;white-space:nowrap;color:{cc}">현재 실측</td>{cur_cells}
     <td class="sub">→ <b style="color:{cc}">{explain['regime_kr']}</b> 원형과 {match}/3축 일치</td></tr>
  </table></div>
  <p class="note">화살표 기준: DI &gt; +0.2 상승(↑) / −0.2~+0.2 횡보·전환(→) / &lt; −0.2 하락(↓). 회복의 동행 '바닥', 둔화의 동행 '전환'은 0 부근(→)을 뜻함.</p>
</div>"""


def _exec_guide(uni, reg, valid=None):
    """수익+방어 균형 전략을 실제로 굴리는 방법 — 국면 다이얼 + 5단계 절차."""
    basket = uni["regime_index_basket"]
    safe = set(uni.get("safe_assets", []))
    cur = reg.get("alloc_regime", "")
    # 공격형(권고) 바스켓의 국면별 자산 구성 요약
    TILT = {
        "recovery":  "QQQ 집중 + SPY·IWM, 금 소량",
        "growth":    "QQQ 중심 + SPY·IWM·EEM·EFA, 금 소량",
        "slowdown":  "SPY·QQQ·DIA + 장기국채 TLT·금",
        "recession": "TLT·GLD·SHY 중심, 주식은 SPY·QQQ 소량",
    }
    rows = ""
    for k in ("recovery", "growth", "slowdown", "recession"):
        b = basket.get(k, {})
        eq = sum(v for s, v in b.items() if s not in safe)
        tilt = TILT[k]
        c = REGIME_COLOR[k]
        on = k == cur
        rows += (f'<tr style="{"background:"+c+"18" if on else ""}">'
                 f'<td style="color:{c};font-weight:700;white-space:nowrap">{KOR[k]}{" ★현재" if on else ""}</td>'
                 f'<td><b>{eq}%</b></td><td>{tilt}</td></tr>')
    cur_eq = sum(v for s, v in basket.get(cur, {}).items() if s not in safe)
    pit_b, pit_spy = _pit_pair(valid)
    return f"""
<div class="card" style="border-color:#22c55e">
  <h4>📋 실행 가이드 — 백테스트와 같은 방식으로 굴리는 법</h4>
  <p class="cap">발표 당시 데이터 기준으로 {_verdict(pit_b, pit_spy)} 아래는 그 결과를 낸 규칙 그대로입니다.</p>
  <div class="tbl-wrap"><table>
   <tr><th>확정 국면</th><th>총 주식비중</th><th>자산 구성</th></tr>
   {rows}
  </table></div>
  <ol class="prose" style="margin:12px 0 0;padding-left:20px">
   <li><b>확정 국면만 따른다</b> — 새 국면이 3개월(침체는 2개월) 이어져야 비중을 바꾼다. 현재 확정 국면은 <b>{reg.get('alloc_regime_kr')} → 주식 {cur_eq}%</b>.</li>
   <li><b>월 1회 점검</b> — 월말에 목표비중으로 맞춘다. 주중 가격 변동이나 한 달짜리 신호로는 바꾸지 않는다.</li>
   <li><b>바스켓 ETF만 쓴다</b> — 섹터 ETF와 개별종목은 이 성과에 들어 있지 않다. 섞으면 위 수치와 다른 전략이 된다.</li>
   <li><b>매달 적립한다면</b> — 아래 적립식 비교를 먼저 본다. 국면에 따라 비중을 바꾸는 방식이 단순 적립보다 나은지 거기서 확인한다.</li>
  </ol>
  <p class="note" style="margin-top:8px">영상은 성장 국면을 신흥국 주도로 보지만, 바스켓은 미국·QQQ 중심이고 신흥국·선진국은 일부만 담는다. 이 구성은 미국 대형 기술주가 유난히 강했던 기간을 보고 정한 것이라 앞으로도 유리하다는 보장은 없다. 교육용.</p>
</div>"""


def _current_validation_panel(reg, uni, bt):
    """역사적 검증과 현재 국면 적용 판단을 분리해 보여주는 패널."""
    regime = reg.get("alloc_regime", "transition")
    label = reg.get("alloc_regime_kr", regime)
    basket = uni.get("regime_index_basket", {}).get(regime, {})
    safe = set(uni.get("safe_assets", []))
    equity = sum(v for symbol, v in basket.items() if symbol not in safe)
    names = uni.get("index_etfs", {})
    rows = "".join(
        f'<tr><td><b>{symbol}</b></td><td>{names.get(symbol, "")}</td><td>{weight}%</td></tr>'
        for symbol, weight in basket.items()
    )
    stress = (bt or {}).get("stress", {}).get("by_regime", {}).get(regime, {})
    stress_rows = "".join(
        f'<tr><td>{scenario}</td><td>{impact * 100:.1f}%</td></tr>'
        for scenario, impact in stress.items()
    )
    bt_period = bt.get("period", "") if bt else ""
    return f"""
<div class="card" style="border-color:#3b82f6">
  <h4>현재 적용 비중 — 확정 국면 {label}</h4>
  <p class="cap">기준일 <b>{reg.get('as_of', '—')}</b> · 역사적 백테스트 기간 <b>{bt_period or '—'}</b></p>
  <div class="kpi"><span>현재 주식비중</span><b>{equity}%</b></div>
  <div class="tbl-wrap"><table><tr><th>티커</th><th>자산</th><th>목표비중</th></tr>{rows}</table></div>
  <div class="tbl-wrap" style="margin-top:10px"><table><tr><th>단순 충격 시나리오</th><th>현재 바스켓 예상 영향</th></tr>{stress_rows}</table></div>
  <p class="note" style="margin-bottom:0">{_allocation_note(reg)}<br>
  <b>중요:</b> 아래 역사적 성과표는 전체 기간의 고정 검증입니다. 국면이 바뀌어도 과거 CAGR·MDD·Sharpe를 다시 쓰지 않습니다. 충격 시나리오는 예측이 아닌 단순 민감도 계산입니다. 실제 의사결정에는 이 패널의 현재 국면 바스켓을 사용합니다.</p>
</div>"""


def _performance_analysis(bt):
    """5년 롤링 최근값과 위기구간 성과를 검증 탭에 표시한다."""
    analysis = (bt or {}).get("analysis", {})
    rolling = analysis.get("rolling", {})
    crisis = analysis.get("crisis", {})
    labels = {"benchmark": "SPY", "basket": "공격형 바스켓", "basket_bal": "균형형 바스켓"}
    if not rolling and not crisis:
        return ""

    def pct(v):
        return f"{v * 100:.1f}%" if v is not None else "—"

    rrows = ""
    for key in ("benchmark", "basket", "basket_bal"):
        item = rolling.get(key)
        if not item:
            continue
        latest = item["latest"]
        worst = item["worst_mdd"]
        rrows += (f"<tr><td>{labels[key]}</td><td>{latest['end']}</td>"
                  f"<td>{pct(latest['return'])}</td><td>{pct(latest['mdd'])}</td>"
                  f"<td>{latest['sharpe']:.2f}</td><td>{pct(worst['mdd'])}</td></tr>")

    crows = ""
    for name, values in crisis.items():
        cells = [f"<td>{name}</td>"]
        for key in ("benchmark", "basket", "basket_bal"):
            stat = values.get(key)
            cells.append(f"<td>{pct(stat['return'])} / {pct(stat['mdd'])}" if stat else "<td>—")
            cells[-1] += "</td>"
        crows += "<tr>" + "".join(cells) + "</tr>"

    return f"""
<div class="card">
  <h4>추가 검증 — 최근 5년 롤링·주요 위기 구간</h4>
  <p class="cap">전체기간 평균에 가려지는 실패 구간을 확인하기 위한 보조 검증입니다. 롤링 성과는 매월 직전 60개월, 위기 성과는 해당 구간의 누적수익률 / 최대낙폭입니다.</p>
  <div class="tbl-wrap"><table><tr><th>전략</th><th>최근 기준월</th><th>5년 수익</th><th>5년 MDD</th><th>5년 Sharpe</th><th>롤링 최악 MDD</th></tr>{rrows}</table></div>
  <div class="tbl-wrap" style="margin-top:10px"><table><tr><th>구간</th><th>SPY</th><th>공격형</th><th>균형형</th></tr>{crows}</table></div>
  <p class="note" style="margin-bottom:0">위기 구간 성과는 과거 사례이며 미래 손실을 제한한다는 보장이 없습니다. 현재 국면 적용 판단은 위의 현재 국면 패널을 우선합니다.</p>
</div>"""


def _pit_card(pit):
    """PIT 결과를 실행 시점 데이터로 표시하고, 키가 없으면 상태를 명확히 알린다."""
    if not pit or pit.get("error"):
        detail = (pit or {}).get("error", "실행 결과 없음")
        return (f'<div class="card" style="border-color:#f59e0b55"><h4>⚠ PIT(발표시점) 무편향 검증</h4>'
                f'<p class="cap" style="margin:0">현재 자동 실행 결과: <b>{detail}</b> '
                '고정된 과거 수치를 현재 검증 결과처럼 표시하지 않습니다. FRED_API_KEY를 GitHub Actions secret으로 등록하면 갱신됩니다.</p></div>')

    def ev(e):
        return (f"{e.get('precision', 0):.2f} / {e.get('recall', 0):.2f} / "
                f"{e.get('f1', 0):.2f} / {e.get('whipsaw_smoothed', 0):.3f}")

    def strat(d):
        x = d.get("basket", {})
        return (f"{x.get('cagr', 0) * 100:.1f}% / {x.get('mdd', 0) * 100:.0f}% / "
                f"{x.get('sharpe', 0):.2f}") if x else "—"

    return f'''<div class="card" style="border-color:#f59e0b55"><h4>⚠ PIT(발표시점) 무편향 검증 — 자동 실행 결과</h4>
<p class="cap" style="margin:0 0 8px">ALFRED vintage로 각 결정월에 실제로 알려진 값만 사용한 검증입니다. 실행시각 <b>{pit.get("run_at", "—")}</b> · 결정월 {pit.get("pit_months", "—")}개</p>
<div class="tbl-wrap"><table><tr><th>기준</th><th>Precision / Recall / F1 / 휘프소</th><th>공격형 CAGR / MDD / Sharpe</th></tr>
<tr style="color:#f59e0b;font-weight:700"><td>발표시점(PIT)</td><td>{ev(pit.get("pit_eval", {}))}</td><td>{strat(pit.get("pit_strategy", {}))}</td></tr>
<tr><td>개정(현재)</td><td>{ev(pit.get("rev_eval", {}))}</td><td>{strat(pit.get("rev_strategy", {}))}</td></tr></table></div>
<p class="cap" style="margin-top:8px">PIT 결과는 발표 지연과 개정의 영향을 포함합니다. 수익·위험은 과거 결과이며 미래를 보장하지 않습니다.</p></div>'''


def _disclosure(bt, no_price):
    """주가를 선행지표로 쓰는 순환성 공시 — 수치는 매번 다시 계산."""
    def basket(d):
        return next((v for v in (d or {}).get("variants", []) if v["key"] == "basket"), None)
    a, b = basket(bt), basket(no_price)
    if not a or not b:
        return ""

    def f(x):
        return f"연 {x['cagr']*100:.1f}% / 최대낙폭 {x['mdd']*100:.0f}% / Sharpe {x['sharpe']:.2f}"
    return (
        '<div class="card" style="border-color:#f59e0b55"><h4>⚠ 주가를 신호로 쓰는 데 따른 한계</h4>'
        '<p class="cap" style="margin:0">선행축에 S&P500 주가가 들어 있어 "주가가 오르면 회복·성장 판정, 그래서 주식을 산다"는 순환이 일부 있습니다. '
        f'주가를 빼고 다시 계산하면 공격형은 <b>{f(b)}</b>, 넣었을 때는 <b>{f(a)}</b>입니다(나중에 수정된 데이터 기준). '
        '이 도구를 "경기 예측력"으로 과신하지 마세요.</p></div>')


def _validation_tab(valid, reg=None, uni=None):
    """검증 탭: NBER 정량검증 + 전략 백테스트(자산곡선·지표)."""
    nber = valid.get("nber", {})
    bt = valid.get("strategy", {})
    nber_html = ""
    if nber and "precision" in nber:
        ll = " · ".join(
            f"{e['nber']} {'미포착' if e['delta_m'] is None else (str(e['delta_m'])+'M')}"
            for e in nber["lead_lag"])
        nber_html = (
            f'<div class="card"><h4>NBER 침체 대비 정량검증 (2000~, 나중에 수정된 데이터 기준)</h4>'
            f'<div class="kpi"><span>Precision</span><b>{nber["precision"]}</b>'
            f'<span>Recall</span><b>{nber["recall"]}</b><span>F1</span><b>{nber["f1"]}</b></div>'
            f'<p class="cap">휘프소율 raw {nber["whipsaw_raw"]} → 평활 {nber["whipsaw_smoothed"]} · '
            f'침체 시차(음수=선행): {ll}</p></div>')
    elif nber.get("error"):
        nber_html = (f'<div class="card" style="border-color:#f59e0b55">'
                     f'<h4>⚠ NBER 침체 검증 일시 불가</h4><p class="cap">{nber["error"]} '
                     f'일반 전략 백테스트는 독립적으로 표시합니다.</p></div>')
    bt_html = ""
    if bt and "variants" in bt:
        def row(s, kind=""):
            cls = {"bench": ' style="color:#22c55e;font-weight:700"',
                   "best": ' style="color:#f59e0b;font-weight:700"'}.get(kind, "")
            mark = " ★" if kind == "best" else (" (벤치)" if kind == "bench" else "")
            label = s["label"]
            return (f'<tr{cls}><td>{label}{mark}</td><td>{s["cagr"]*100:.1f}%</td>'
                    f'<td>{s["mdd"]*100:.0f}%</td><td>{s["sharpe"]}</td>'
                    f'<td>{s.get("ann_turnover","-") if kind!="bench" else "-"}</td></tr>')
        rows = row(bt["benchmark"], "bench")
        for s in sorted(bt["variants"], key=lambda x: x["sharpe"], reverse=True):
            rows += row(s, "best" if s["key"] == bt["best"] else "")
        bt_html = (
            f'<div class="card"><h4>참고: 나중에 수정된 데이터 기준 백테스트 ({bt["period"]})</h4>'
            f'<div class="tbl-wrap"><table><tr><th>전략</th><th>CAGR</th><th>MDD</th><th>Sharpe</th><th>연회전</th></tr>{rows}</table></div>'
            f'<p class="cap">비용 편도 {bt["params"]["cost_oneway"]*100}%(스프레드·슬리피지 포함) · 추세필터 {bt["params"]["trend_filter"]} · '
            f'Sharpe는 무위험수익률(3M 국채, {bt["params"].get("risk_free", "")}) 차감한 초과수익 기준. '
            f'★=이 표(나중에 수정된 데이터 기준)에서 Sharpe가 가장 높은 전략. 결과는 실행 시점의 바스켓·가격·금리 데이터로 계산됩니다.</p>'
            f'{_canvas("btChart", "전략별 누적 자산 추이. 최종 성과는 위 표와 같음")}</div>')
    disclosure = _disclosure(bt, valid.get("no_price"))

    pit_card = _pit_card(valid.get("pit", {}))

    # ── 적립식(DCA) 비교 ──
    dca = bt.get("dca", {}) if bt else {}
    dca_html = ""
    if dca.get("rows"):
        n_mo = len(dca.get("curves", {}).get("dates", []))
        drows = ""
        for r in dca["rows"]:
            hi = r["key"] == "benchmark"  # 비교 기준
            cls = ' style="color:#22c55e;font-weight:700"' if hi else ""
            irr = f'{r["irr"]*100:.1f}%' if r.get("irr") is not None else "-"
            drows += (f'<tr{cls}><td>{r["label"]}{" (비교 기준)" if hi else ""}</td>'
                      f'<td>{r["multiple"]}x</td><td>{irr}</td><td>{r["mdd"]*100:.0f}%</td></tr>')
        dca_html = (
            f'<div class="card"><h4>💰 적립식(매달 정액 납입) 백테스트 — {n_mo//12}년 {n_mo%12}개월</h4>'
            f'<p class="cap">목돈 한 번이 아니라 <b>매달 같은 금액</b>을 납입. <b>QQQ·SPY</b>는 단순 적립, '
            f'<b>QQQ75/GLD25</b>는 금 25%를 섞어 매월 리밸런싱, <b>공격형·균형형</b>은 국면 전환 시에만 기존분 교체(겹치는 자산 유지)+신규는 현재 국면 매입. '
            f'수익배수=최종평가액÷총납입, IRR=납입시점 반영 연환산(money-weighted), MDD=평가액 최대낙폭.</p>'
            f'<div class="tbl-wrap"><table><tr><th>전략</th><th>수익배수</th><th>연환산 IRR</th><th>평가액 MDD</th></tr>{drows}</table></div>'
            f'{_canvas("dcaChart", "적립 방식별 평가액 추이. 최종 결과는 위 표와 같음")}'
            f'<p class="cap" style="margin-top:10px"><b>① 적립식엔 국면 타이밍이 안 맞는다.</b> 공격형·균형형이 단순 적립보다 못하다 — '
            f'적립금은 자금이 나중에 쌓이고 <b>폭락장이 곧 싸게 사는 기회</b>인데 국면 방어가 그때 주식을 줄여 기회를 놓치고, '
            f'거시 신호도 느려(2022 낙폭을 늦게 인식) 평가액 MDD를 못 줄인다. '
            f'<b>② QQQ에 금을 섞은 방식은 과거에 결과가 좋았지만 추천은 아니다.</b> '
            f'QQQ와 금 모두 이 기간에 유난히 강했던 자산이라, 결과를 알고 고른 조합에 가깝다. '
            f'금은 위기(2008·2022)에 올라 QQQ를 안 팔고도 방어가 된다(채권 TLT은 2022 동반폭락으로 실패).</p>'
            f'<p class="note" style="margin-top:8px">⚠ <b>금에 대한 정직한 한계:</b> 2006~2026은 저금리·QE·달러약세로 <b>금에 유리한 레짐</b>이었다. '
            f'2013~2018 금 약세기엔 QQQ75/GLD25가 QQQ 단순적립보다 <b>수익이 낮았다</b>(낙폭 방어는 유지). '
            f'금 비중은 25~35%에서 매끄럽게 변해 과적합은 아니지만(높일수록 수익↓·낙폭↓), 금 우위가 미래에도 이어진다는 보장은 없다. '
            f'"QQQ보다 수익↑+낙폭↓ 동시"는 무레버리지로 불가능 — 금쿠션은 <b>QQQ 수익을 약간 양보하고 낙폭을 사는</b> 트레이드오프다.</p></div>')

    current = _current_validation_panel(reg, uni, bt) if reg and uni else ""
    analysis_html = _performance_analysis(bt)
    return f"""
{current}
{pit_card}
{bt_html}
{analysis_html}
{_risk_evidence_card(valid.get("risk_evidence"))}
{disclosure}
{dca_html}
{nber_html}
<p class="note">국면 판정 정확도(NBER)와 전략 수익/위험을 분리 검증. '맞히는 것'과 '버는 것'은 별개 — 둘 다 수치로 본다.</p>"""


_MONTHLY_MACRO = ("payems", "indpro", "retail_sales", "unrate", "cpi",
                  "wages", "tcu", "new_orders", "umcsent")


def _data_freshness():
    """월간 매크로·시장 최신일과 코어 입력 중 가장 오래된 관측일."""
    with SessionLocal() as s:
        mac_rows = s.execute(
            select(MacroSeries.series_id, func.max(MacroSeries.obs_date))
            .where(MacroSeries.series_id.in_(_MONTHLY_MACRO))
            .group_by(MacroSeries.series_id)).all()
        mac = max((r[1] for r in mac_rows if r[1]), default=None)
        prc = s.execute(select(func.max(MarketPrice.obs_date))).scalar()
        core_ids = s.execute(
            select(IndicatorMeta.id).where(IndicatorMeta.is_core.is_(True), IndicatorMeta.axis.in_(AXIS_KR))
        ).scalars().all()
        core_rows = s.execute(
            select(MacroSeries.series_id, func.max(MacroSeries.obs_date))
            .where(MacroSeries.series_id.in_(core_ids)).group_by(MacroSeries.series_id)
        ).all()
    # 월간 지표는 해당 월 데이터 → "YYYY년 M월" 표기
    mac_kr = f"{mac.year}년 {mac.month}월" if mac else "—"
    prc_kr = f"{prc.month}/{prc.day}" if prc else "—"
    oldest = min((d for _, d in core_rows if d), default=None)
    return mac_kr, prc_kr, oldest.isoformat() if oldest else "—"


STALE_DAYS = 9  # 매주 월요일 갱신 + GitHub 예약 지연 여유


def _stale_banner(built):
    """갱신이 멈추면 페이지도 그대로라, 보는 시점에 브라우저가 생성 시각을 확인해 띄운다."""
    kst = datetime.fromisoformat(built).astimezone(timezone(timedelta(hours=9)))
    return (f'<div id="stale" class="stale" role="alert" hidden data-built="{built}" data-days="{STALE_DAYS}">'
            f'⚠ <b>자동 갱신이 멈춘 것 같습니다.</b> 이 화면은 {kst:%Y-%m-%d %H:%M}(한국 시간)에 만들어진 뒤 '
            '<span id="staleDays"></span>일째 그대로입니다. 지금 판단에 쓰지 마세요.</div>')


TABS = [("dash", "① 대시보드", ""), ("ind", "② 지표", "(선행·동행·후행)"), ("val", "③ 검증", "(백테스트)"),
        ("ref", "④ 참고", "(섹터·종목)"), ("doc", "⑤ 설명", "")]


def _tab_buttons():
    out = ""
    for i, (tid, name, long) in enumerate(TABS):
        extra = f'<span class="tlong">{long}</span>' if long else ""
        out += (f'<button type="button" role="tab" id="t_{tid}" class="tab-btn{" on" if i == 0 else ""}" data-t="{tid}" '
                f'aria-controls="{tid}" aria-selected="{"true" if i == 0 else "false"}" tabindex="{0 if i == 0 else -1}">'
                f'{name}{extra}</button>')
    return f'<div class="tabs" role="tablist" aria-label="화면 선택">{out}</div>'


def _canvas(cid, label, cls=""):
    return f'<div class="chart {cls}"><canvas id="{cid}" role="img" aria-label="{label}"></canvas></div>'


def build(out_path=None):
    (reg, timeline, rec_by, te_list, sectors, indicators,
     uni, stocks_detail, explain, valid) = _gather()
    out_path = out_path or (ROOT_DIR / "report.html")
    bt_curves = valid.get("strategy", {}).get("curves", {})
    dca_curves = valid.get("strategy", {}).get("dca", {}).get("curves", {})
    eff_by_id = {p["id"]: p for p in explain.get("per", [])}

    def _hot_badge(m):
        return m.replace("⚠과열", '<span style="color:#ef4444;font-weight:700">⚠과열</span>')
    stock_rows = "".join(
        f'<tr><td>{s["rank"]}</td><td class="sym">{s["symbol"]}</td>'
        f'<td><b>{s["name"]}</b></td><td>{s["gics_kr"]} · <span class="sub">{s["sub"]}</span></td>'
        f'<td style="text-align:center">{_rsi_chip(s.get("rsi"))}</td>'
        f'<td class="mtr">{_hot_badge(s["metric"])}</td></tr>'
        for s in stocks_detail)
    stock_table = (f'''<div class="tbl-wrap"><table>
   <tr><th>#</th><th>종목</th><th>종목명</th><th>섹터 · 세부업종</th><th>RSI</th><th>지표</th></tr>
   {stock_rows}
  </table></div>''' if stock_rows else
                   '<p class="prose"><b>이번에는 조건을 통과한 종목이 없습니다.</b></p>')

    # 자산배분 바스켓 총 주식비중(현재 국면)
    _breg = reg.get("alloc_regime")
    _basket = uni.get("regime_index_basket", {}).get(_breg, {})
    _safe = set(uni.get("safe_assets", []))
    equity_pct = sum(w for e, w in _basket.items() if e not in _safe)

    # 배너 권장 스탠스 1줄 + 잠정/확정 배지(B1/B2)
    _STANCE = {"recovery": "QQQ 중심 공격", "growth": "QQQ 중심 공격",
               "slowdown": "방어·배당 + 채권", "recession": "안전자산 최대", "transition": "중립·관망"}
    stance_short = _STANCE.get(_breg, "중립·관망")
    prov_badge = ('<span style="background:#f59e0b22;color:#f59e0b;border:1px solid #f59e0b;'
                  'border-radius:20px;padding:1px 9px;font-weight:700;font-size:12px">⚠ 새 신호 확정 전</span>'
                  if reg.get("pending") else '<span style="color:#22c55e;font-weight:700">✓ 최신 신호와 일치</span>')

    # 진행 중인 달의 잠정 국면 — 히트맵에 '잠정'으로 표기
    prov_tail = provisional_tail()
    if prov_tail:
        _pv = " · ".join(
            f"{int(p['d'][5:7])}월 {KOR.get(p['regime'],'')}?(선행 {p['L']:+.2f})" for p in prov_tail)
        prov_note = (f'<p class="cap" style="margin-top:6px">🔶 <b>잠정 셀</b>(점선·흐림): {_pv}. 아직 끝나지 않은 달이라 '
                     f'확정 개월 수에 넣지 않습니다. 새 발표가 없는 지표는 직전 방향을 유지합니다.</p>')
    else:
        prov_note = ""

    # 데이터 최신성(오해 방지): 국면은 월간 매크로 발표 주기에 묶임 / 시장가는 매주 갱신
    _mac_kr, _prc_kr, _oldest_core = _data_freshness()
    built = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _built_kst = datetime.now(timezone(timedelta(hours=9))).strftime("%m/%d %H:%M")
    freshness = (
        '<div class="fresh">📊 <b>월간 지표</b> {mac}까지 (FRED 최신 발표) · '
        '<b>시장가격</b> {prc} 갱신 · <b>코어 입력 최저 관측일</b> {oldest} · <b>화면 생성</b> {built}'
        '<span class="mobhide"> · 국면 날짜는 월간 지표 발표 주기를 따릅니다</span></div>'
    ).format(mac=_mac_kr, prc=_prc_kr, oldest=_oldest_core, built=_built_kst)

    # 영상 슬라이드 이미지 (상대경로 — 프로젝트 루트)
    imgs = [("경기 국면 판단 기준 + 4국면 흐름", "../IMG_2127.PNG"),
            ("국가 및 지수 로테이션", "../IMG_2129.PNG"),
            ("업종 및 산업 로테이션", "../IMG_2130.PNG")]

    legend = " ".join(f'<span class="lg"><i style="background:{c}"></i>{KOR[k]}</span>'
                      for k, c in REGIME_COLOR.items())

    # DI 차트 국면 배경 밴드 (연속 같은 국면 구간)
    bands = []
    if timeline:
        st = 0
        for i in range(1, len(timeline) + 1):
            if i == len(timeline) or timeline[i]["r"] != timeline[st]["r"]:
                bands.append({"s": st, "e": i - 1, "color": REGIME_COLOR.get(timeline[st]["r"], "#1f2937")})
                st = i

    # 섹터 모멘텀 막대
    mx = max((abs(s["mom"]) for s in sectors), default=1) or 1
    sector_bars = ""
    for s in sectors:
        col = "#22c55e" if s["mom"] >= 0 else "#ef4444"
        w = abs(s["mom"]) / mx * 100
        sector_bars += (
            f'<div class="sbar"><span class="ssym">{s["symbol"]}</span>'
            f'<span class="sname" title="{s["name"]}">{s["name"]}</span>'
            f'<span class="strack"><i style="width:{w:.0f}%;background:{col}"></i></span>'
            f'<span class="sval" style="color:{col}">{s["mom"]:+.1f}%</span></div>'
        )

    def rec_rows(layer):
        return "".join(
            f"<tr><td>{r['rank'] or ''}</td><td class='sym'>{r['symbol']}</td><td>{r['rationale']}</td></tr>"
            for r in rec_by.get(layer, []))

    te_cards = "".join(
        f'<div class="card"><h4>{t["name"]}</h4>'
        f'<div class="big">{"수집 실패" if t["value"] is None else t["value"]} <span class="per">{t["period"]}</span></div>'
        f'<div class="fc">예측(Forecast): {t["forecast"] or "없음"}</div></div>' for t in te_list)

    slide_imgs = "".join(
        f'<figure><figcaption>{cap}</figcaption><img src="{src}" alt="{cap}" loading="lazy"/></figure>' for cap, src in imgs)

    trig = reg.get("recession_trigger", {})
    risk = reg["macro_risk"]
    rc = REGIME_COLOR.get(_breg, "#666")
    sc = reg["scores"]

    html = f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>미국 경기 국면 센싱 대시보드</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4"></script>
<style>
:root{{color-scheme:dark}}
*{{box-sizing:border-box}}
html{{overflow-x:hidden}}
body{{font-family:-apple-system,'Apple SD Gothic Neo',sans-serif;background:#0b0f17;color:#e5e7eb;margin:0;padding:24px;max-width:1180px;margin:auto;overflow-x:hidden}}
h1{{font-size:21px}} h2{{font-size:15px;color:#93c5fd;margin-top:30px;border-bottom:1px solid #1f2937;padding-bottom:6px}} h3{{font-size:14px}}
.tabs{{display:flex;flex-wrap:wrap;gap:8px;margin:18px 0 8px}}
.tab-btn{{background:#111827;border:1px solid #1f2937;color:#9ca3af;padding:9px 18px;border-radius:9px;cursor:pointer;font-size:14px;font-weight:600}}
.tab-btn:hover{{color:#e5e7eb}} .tab-btn:focus-visible,summary:focus-visible{{outline:2px solid #93c5fd;outline-offset:2px}}
.tab-btn{{font-family:inherit}}
.stale{{background:#7f1d1d;border:1px solid #ef4444;color:#fff;border-radius:10px;padding:12px 16px;margin:8px 0;font-size:14px;line-height:1.6}} .stale[hidden]{{display:none}}
.chart{{position:relative;height:300px}} .chart.small{{height:180px}}
.tab-btn.on{{background:#1e3a5f;border-color:#3b82f6;color:#fff}}
.tab{{display:none}} .tab.on{{display:block}}
.banner{{background:linear-gradient(135deg,{rc}22,#111827);border:1px solid {rc};border-radius:14px;padding:20px 24px;display:flex;gap:28px;align-items:center;flex-wrap:wrap}}
.banner .rg{{font-size:34px;font-weight:700;color:{rc}}}
.fresh{{background:#111827;border:1px solid #1f2937;border-radius:9px;padding:8px 14px;margin-top:8px;font-size:12.5px;color:#9ca3af}}
.fresh b{{color:#cbd5e1;font-weight:600}}
.meta{{color:#9ca3af;font-size:13px;line-height:1.7}}
.scores{{display:flex;gap:18px}} .scores div{{text-align:center}} .scores b{{font-size:22px}}
.stance{{background:#0b0f17;border:1px solid #22c55e55;border-radius:10px;padding:8px 14px;line-height:1.5}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:18px}}
.igrid{{display:grid;grid-template-columns:repeat(2,1fr);gap:16px}}
.rgrid{{display:grid;grid-template-columns:repeat(2,1fr);gap:16px}}
.card{{background:#111827;border:1px solid #1f2937;border-radius:10px;padding:14px}}
.card .big{{font-size:26px;font-weight:700}} .card .per{{font-size:13px;color:#9ca3af}} .card .fc{{font-size:12px;color:#9ca3af;margin-top:4px}}
.ihead{{display:flex;justify-content:space-between;align-items:center}} .ihead b{{font-size:14px}}
.badge{{font-size:11px;padding:2px 8px;border-radius:20px}}
.icur{{font-size:12px;color:#9ca3af;margin:4px 0}} .icur b{{color:#e5e7eb;font-size:15px}}
.iexp{{font-size:12px;color:#9ca3af;line-height:1.6;margin:8px 0 0}}
.rcard h4{{margin:0 0 10px}} .rrow{{font-size:12.5px;line-height:1.6;border-bottom:1px solid #1f2937;padding:5px 0;display:flex;gap:10px}}
.rrow span:first-child{{color:#9ca3af;min-width:70px;flex-shrink:0}} .rrow.alert{{color:#f59e0b}}
table{{width:100%;border-collapse:collapse;font-size:13px}} th,td{{padding:6px 8px;text-align:left;border-bottom:1px solid #1f2937}}
.sym{{font-weight:700;color:#93c5fd}}
.sub{{color:#9ca3af;font-size:12px}} .mtr{{color:#22c55e;font-size:12px;white-space:nowrap}}
.rsi{{display:inline-block;min-width:30px;text-align:center;font-size:12px;font-weight:700;border-radius:6px;padding:2px 6px}}
.pf{{width:100%;border-collapse:collapse}} .pf td{{padding:5px 8px;font-size:13px;border-bottom:1px solid #161c28}}
.pf td.wt{{text-align:right;font-weight:700;color:#e5e7eb;white-space:nowrap}}
.pf th.grp{{text-align:left;font-size:11px;font-weight:700;padding:8px 8px 3px;letter-spacing:.3px}}
.pf th.grp.core{{color:#93c5fd}} .pf th.grp.safe{{color:#9ca3af}}
table.heat{{font-size:11px;text-align:center}} table.heat td,table.heat th{{border:1px solid #0b0f17;text-align:center;padding:3px 4px;color:#0b0f17;font-weight:600}} table.heat th,table.heat td.yr,table.heat td.prov{{color:#e5e7eb}}
table.heat td.yr{{background:#111827;font-weight:700}}
.lg{{margin-right:14px;font-size:12px}} .lg i{{display:inline-block;width:12px;height:12px;border-radius:2px;margin-right:4px;vertical-align:-1px}}
figure{{margin:0}} figure img{{width:100%;border-radius:8px;border:1px solid #1f2937}} figcaption{{font-size:12px;color:#9ca3af;margin-bottom:6px}}
.alert{{font-weight:600}} .ok{{color:#22c55e}} .warn{{color:#ef4444}}
.prose{{font-size:13.5px;line-height:1.85;color:#cbd5e1}} .prose b{{color:#fff}} .prose li{{margin:4px 0}}
.note{{font-size:12px;color:#9ca3af;margin-top:6px}}
.cap{{font-size:12.5px;color:#9ca3af;margin:2px 0 12px;line-height:1.65}}
.basis .axisrow{{padding:9px 0;border-bottom:1px solid #1f2937}}
.axhd{{font-size:13px;font-weight:600;margin-bottom:7px}} .axhd b{{font-size:14px}}
.chips{{display:flex;flex-wrap:wrap;gap:6px}}
.chip{{font-size:11.5px;color:#cbd5e1;background:#0b0f17;border:1px solid #1f2937;border-radius:20px;padding:3px 9px}}
.vecline{{margin-top:12px;font-size:13px;display:flex;flex-wrap:wrap;gap:8px;align-items:center}}
.dist{{font-size:12px;color:#9ca3af;border:1px solid #1f2937;border-radius:6px;padding:3px 9px}} .dist.on{{color:#fff;font-weight:700}}
.dirb{{font-size:11px;border:1px solid;border-radius:20px;padding:2px 8px;margin-left:6px}}
.sbar{{display:flex;align-items:center;gap:10px;padding:7px 0;border-bottom:1px solid #1f2937;font-size:13px}}
.ssym{{font-weight:700;color:#93c5fd;width:46px;flex-shrink:0}}
.sname{{color:#cbd5e1;width:150px;flex-shrink:0;font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.strack{{flex:1;height:9px;background:#1f2937;border-radius:5px;position:relative;overflow:hidden}}
.strack i{{position:absolute;left:0;top:0;height:100%;border-radius:5px}}
.sval{{width:58px;text-align:right;font-weight:700;flex-shrink:0}}
.kpi{{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap;margin:8px 0}}
.kpi span{{color:#9ca3af;font-size:12px}} .kpi b{{font-size:20px;margin-right:14px}}
.teimg{{margin-top:8px}} .teimg summary{{cursor:pointer;font-size:12px;color:#93c5fd}}
.teimg img{{width:100%;border:1px solid #1f2937;border-radius:8px;margin-top:8px;background:#fff}}
.tbl-wrap{{overflow-x:auto;-webkit-overflow-scrolling:touch}}
@media (max-width:640px){{
  .chart{{height:260px}} .chart.small{{height:170px}}
  body{{padding:12px}}
  h1{{font-size:17px;line-height:1.4}} h2{{font-size:14px;margin-top:22px}}
  .banner{{padding:15px 16px;gap:14px}} .banner .rg{{font-size:26px}}
  .scores{{gap:14px;flex-wrap:wrap}} .scores b{{font-size:18px}}
  .grid,.igrid,.rgrid{{grid-template-columns:1fr;gap:12px}}
  .tab-btn{{padding:8px 10px;font-size:13px;flex:1 1 auto;white-space:nowrap;text-align:center}}
  .tlong{{display:none}}
  .stance{{width:100%}}
  .card{{padding:12px}} .card .big{{font-size:22px}}
  table{{font-size:12px}} th,td{{padding:5px 5px;vertical-align:top}}
  th{{white-space:nowrap;font-size:11px}}
  td.sym{{white-space:nowrap;font-weight:700}}
  td b,td .sub,.mtr{{overflow-wrap:anywhere}}
  .sub{{font-size:11px}}
  .mobhide{{display:none}}
  .mtr{{white-space:normal}}
  .tbl-wrap table{{min-width:0}}
  .tbl-wrap table.heat{{min-width:640px}}
  .sname{{width:96px}} .ssym{{width:42px}} .sval{{width:48px}}
  .kpi b{{font-size:17px;margin-right:10px}}
  .rrow{{flex-wrap:wrap;gap:2px 10px}} .rrow span:first-child{{min-width:60px}}
  .vecline,.chips{{gap:6px}} .dist{{padding:3px 6px;font-size:11px}}
  figure img{{border-radius:6px}}
}}
</style></head><body>
<h1>🇺🇸 미국 경기 국면 센싱 대시보드 <span style="font-size:12px;color:#9ca3af">기준 {reg.get('as_of')}</span></h1>
{_tab_buttons()}
{_stale_banner(built)}

<!-- ===== 탭1 대시보드 ===== -->
<div class="tab on" id="dash" role="tabpanel" aria-labelledby="t_dash">
<div class="banner">
  <div><div class="meta">확정 국면</div><div class="rg">{reg.get('alloc_regime_kr')}</div><div class="meta">최신 신호: {reg.get('regime_kr')}(신뢰도 {reg.get('confidence')}) · {prov_badge}</div></div>
  <div class="stance"><div class="meta">백테스트와 같은 비중</div><div><b style="font-size:20px;color:#22c55e">주식 {equity_pct}%</b> · {stance_short}</div></div>
  <div class="scores">
    <div><div class="meta">선행</div><b style="color:#3b82f6">{sc['leading']:+.2f}</b></div>
    <div><div class="meta">동행</div><b style="color:#22c55e">{sc['coincident']:+.2f}</b></div>
    <div><div class="meta">후행</div><b style="color:#f59e0b">{sc['lagging']:+.2f}</b></div>
  </div>
  <div class="meta">침체 트리거: <span class="alert {'warn' if trig.get('alert') else 'ok'}">{'⚠ 경보' if trig.get('alert') else '정상'}</span><br>{trig.get('detail','')}<br>물가·금리 위험: <span class="alert" style="color:{RISK_COLOR[risk['level']]}">{risk['label']}</span></div>
</div>
{freshness}

<h2>지금 비중과 과거 성과</h2>
<div class="grid">
  <div class="card"><h4>자산배분 바스켓 <span style="color:{rc}">· 주식 {equity_pct}%</span></h4>
    <p class="cap" style="margin:2px 0 8px">{_allocation_note(reg)} 이 비중은 함께 표시한 과거 성과를 계산한 비중과 같습니다.</p>
    {_portfolio(uni, _breg)}</div>
  {_headline_perf(valid)}
</div>
{_risk_card(risk, valid.get("risk_evidence"))}
{_switch_card(explain, reg, uni)}
{_dca_card(valid)}

<h2>최신 신호의 판정 근거 (왜 {reg.get('regime_kr')}인가)</h2>
{_basis_panel(explain, reg)}
{_regime_matrix(explain, reg)}

<h3 style="margin-top:18px">핵심 지표 실측값 <span style="font-size:11px;color:#9ca3af">— 위 판정의 입력 데이터 (Trading Economics, 사용자 지정 소스)</span></h3>
<p class="cap">위 판정 근거의 선행·후행 축을 움직이는 실제 현재값. <b>실업률(후행)</b>이 직전월·예측치 대비 연속 상승하면 침체 확정 신호, <b>ISM PMI(선행)</b>가 50 이상이면 제조업 확장 → 선행 DI를 끌어올림.</p>
<div class="grid">{te_cards}</div>

<h2>3축 확산지수 추이 (Diffusion Index)</h2>
<p class="cap">배경색 = 그 시점 경기 국면, 선 = 선행·동행·후행 방향성(3개월 평활, +1 확장 / −1 수축). 세 선이 모두 +로 정렬→성장, 선행부터 −로 꺾임→둔화·침체.</p>
<div>{legend}</div>
{_canvas("diChart", "선행·동행·후행 확산지수 추이와 국면 배경")}

<h2>연도별 경기 국면 히트맵 (2000~)</h2>
<p class="cap">한 칸 = 그 달 말에 알 수 있던 지표로 판정한 확정 국면. 회복→성장→둔화→침체 순환을 한눈에.</p>
<div>{legend}</div>{_heatmap(timeline, prov_tail)}
{prov_note}

</div>

<!-- ===== 탭2 지표 ===== -->
<div class="tab" id="ind" role="tabpanel" aria-labelledby="t_ind">
<p class="prose">경기 국면은 <b>선행→동행→후행</b> 순으로 신호가 전이된다. 아래는 각 축의 참조 지표·현재값·<b>최근 10년</b> 추이와 의미. 우리 인터랙티브 차트와 ‘TE 원본 차트’ 모두 10년으로 정렬.</p>
{_indicator_cards(indicators, eff_by_id)}
<p class="note">각 지표 카드의 ‘TE 원본 차트’를 펼치면 Trading Economics 원본 이미지가 보입니다(전 {len(indicators)}개 지표 중 TE 페이지 있는 지표). t10y2y(금리차)는 TE 단일 차트가 없어 인터랙티브 차트만 제공.</p>
</div>

<!-- ===== 탭3 검증 ===== -->
<div class="tab" id="val" role="tabpanel" aria-labelledby="t_val">
<h2>과거 성과 — 발표 당시 데이터 기준</h2>
{_headline_perf(valid)}
<h2>실행 가이드</h2>
{_exec_guide(uni, reg, valid)}
<h2>전략 검증 — "맞히는가" & "버는가"</h2>
{_validation_tab(valid, reg, uni)}
</div>

<!-- ===== 탭4 참고(섹터·종목) — 권고 비중과 무관 ===== -->
<div class="tab" id="ref" role="tabpanel" aria-labelledby="t_ref">
<h2>섹터·종목 참고 — {reg.get('alloc_regime_kr')} 국면</h2>
<div class="card" style="border-color:#f59e0b;margin-bottom:16px"><p class="prose" style="margin:0"><b>매수 추천이 아닙니다.</b> 여기 나온 섹터와 종목은 권고 비중에 들어 있지 않고, 이 선별 방식은 수익이 검증되지 않았습니다. 섹터를 골라 담는 전략은 검증 탭의 백테스트에서 SPY보다 성과가 낮았습니다. 어느 산업이 강한지 살펴보는 용도로만 쓰세요.</p></div>
<div class="card"><h4>이 국면에 유리하다고 보는 섹터 ETF (6개월 수익률순)</h4>{sector_bars}</div>
<div class="card" style="margin-top:16px">
  <h4>S&P500 개별종목 — 조건을 통과한 종목</h4>
  <p class="note" style="margin:0 0 10px">위에서 6개월 수익률이 플러스인 섹터의 종목을 모멘텀·시가총액·과열 정도로 점수화합니다. <b>점수가 0 이하이거나 극단 과열(RSI 75 초과 또는 6개월 100% 초과 상승)이면 제외</b>하며, 통과한 종목이 없으면 비워 둡니다. 목록은 매주 크게 바뀔 수 있습니다.</p>
  {stock_table}
</div>
</div>

<!-- ===== 탭5 설명 ===== -->
<div class="tab" id="doc" role="tabpanel" aria-labelledby="t_doc">
<h2>국면 센싱이란?</h2>
<div class="prose">
자본시장 가격(선행)이 거시경제 변화를 가장 먼저 반영하고, 실물 경제(동행)가 뒤따르며, 고용·임금(후행)이 마지막에 국면 전환을 확정한다. 이 <b>시차 구조</b>를 이용해 현재가 4국면 중 어디인지 판정한다.
<ul>
<li><b>판정 방법</b>: 축마다 지표들의 방향(상승/횡보/하락)을 <b>확산지수(Diffusion Index)</b>로 집계 → (선행,동행,후행) 조합을 4국면 원형과 거리 비교 → 가장 가까운 국면 + 신뢰도.</li>
<li><b>휘프소 방어</b>: 새 국면이 <b>3개월 연속</b> 유지돼야 확정(잠정→확정). 단월 급변에 흔들리지 않게.</li>
<li><b>침체 확정 트리거</b>: 선행·동행이 꺾인 뒤 <b>실업률이 직전치·예측치 대비 연속 상승</b>하면 둔화→침체로 확정, 안전자산 최대화.</li>
<li><b>유연성</b>: 2010년대 이후 무제한 유동성으로 둔화→침체를 건너뛰기도 한다(2020·2022~23). 4국면 순차 전이를 강제하지 않는다.</li>
</ul>
4국면은 <b>회복→성장→둔화→침체</b>로 순환하며, 1바퀴 약 4~5.5년. 침체가 가장 짧고 성장·둔화가 길다.
</div>

<h2>국면별 의미와 투자 (지침 정리)</h2>
{_regime_cards(uni)}

<h2>영상 핵심 슬라이드</h2>
<div class="grid">{slide_imgs}</div>
<p class="note">출처: "까다로운 6월 FOMC" (2026-06-17, Money Comics/버디버디), NH 백찬규 센터장. youtube_report.md·지침.md 기반.</p>
</div>

<script>
const tabs=[...document.querySelectorAll('.tab-btn')];
const openTab=(b,focus)=>{{
  tabs.forEach(x=>{{const on=x===b;x.classList.toggle('on',on);x.setAttribute('aria-selected',on);x.tabIndex=on?0:-1;
    document.getElementById(x.dataset.t).classList.toggle('on',on);}});
  // 숨겨진 탭의 차트는 크기가 0 이므로 열릴 때 다시 잰다
  document.querySelectorAll('#'+b.dataset.t+' canvas').forEach(c=>window.Chart&&Chart.getChart(c)?.resize());
  if(focus)b.focus();
}};
const fromHash=()=>openTab(tabs.find(b=>'#'+b.dataset.t===location.hash)||tabs[0]);
tabs.forEach((b,i)=>{{
  b.onclick=()=>{{openTab(b);history.replaceState(null,'','#'+b.dataset.t);}};
  b.onkeydown=e=>{{const n={{ArrowRight:i+1,ArrowLeft:i-1,Home:0,End:tabs.length-1}}[e.key];
    if(n===undefined)return;e.preventDefault();const t=tabs[(n+tabs.length)%tabs.length];openTab(t,true);history.replaceState(null,'','#'+t.dataset.t);}};
}});
addEventListener('hashchange',fromHash);fromHash();
const st=document.getElementById('stale'),age=Math.floor((Date.now()-Date.parse(st.dataset.built))/864e5);
if(age>=+st.dataset.days){{document.getElementById('staleDays').textContent=age;st.hidden=false;}}
const TL={json.dumps(timeline)}, IND={json.dumps({i["id"]: i["series"] for i in indicators})}, BANDS={json.dumps(bands)};
const LEN=TL.length;
// 높이는 .chart 가 정하고, 점을 정확히 누르지 않아도 그 날짜 값을 모두 보여준다
Chart.defaults.maintainAspectRatio=false;Chart.defaults.animation=false;Chart.defaults.interaction.mode='index';Chart.defaults.interaction.intersect=false;
const sm=(arr,w=3)=>arr.map((_,i)=>{{let s=0,n=0;for(let j=Math.max(0,i-w+1);j<=i;j++){{if(arr[j]!=null){{s+=arr[j];n++;}}}}return n?s/n:null;}});
// 국면 배경 밴드 플러그인
const bandPlugin={{id:'bands',beforeDatasetsDraw(c){{const xs=c.scales.x,a=c.chartArea,ctx=c.ctx;BANDS.forEach(b=>{{
  const x1=xs.getPixelForValue(b.s);const x2=(b.e+1<LEN)?xs.getPixelForValue(b.e+1):a.right;
  ctx.save();ctx.fillStyle=b.color+'2e';ctx.fillRect(x1,a.top,x2-x1,a.bottom-a.top);ctx.restore();}});}}}};
const lineOpt=()=>({{plugins:{{legend:{{display:false}}}},scales:{{x:{{ticks:{{color:'#9ca3af',maxTicksLimit:6}},grid:{{display:false}}}},y:{{ticks:{{color:'#9ca3af'}},grid:{{color:'#1f2937'}}}}}}}});
new Chart(diChart,{{type:'line',plugins:[bandPlugin],data:{{labels:TL.map(x=>x.d),datasets:[
 {{label:'선행',data:sm(TL.map(x=>x.L)),borderColor:'#60a5fa',borderWidth:2,pointRadius:0,tension:.35}},
 {{label:'동행',data:sm(TL.map(x=>x.C)),borderColor:'#4ade80',borderWidth:2,pointRadius:0,tension:.35}},
 {{label:'후행',data:sm(TL.map(x=>x.Lag)),borderColor:'#fbbf24',borderWidth:2,borderDash:[6,3],pointRadius:0,tension:.35}}]}},
 options:{{plugins:{{legend:{{labels:{{color:'#e5e7eb'}}}}}},scales:{{x:{{ticks:{{color:'#9ca3af',maxTicksLimit:14}},grid:{{display:false}}}},y:{{ticks:{{color:'#9ca3af',stepSize:0.5}},grid:{{color:'#1f293755'}},min:-1.1,max:1.1}}}}}}}});
for(const id in IND){{const el=document.getElementById('c_'+id);if(!el)continue;const d=IND[id];
 new Chart(el,{{type:'line',data:{{labels:d.map(x=>x[0]),datasets:[{{data:d.map(x=>x[1]),borderColor:'#60a5fa',borderWidth:1.3,pointRadius:0,tension:.2,fill:true,backgroundColor:'#60a5fa18'}}]}},options:lineOpt()}});}}
const BT={json.dumps(bt_curves)};
if(BT.dates&&document.getElementById('btChart')){{new Chart(btChart,{{type:'line',data:{{labels:BT.dates,datasets:[
  {{label:'SPY 단순보유',data:BT.benchmark,borderColor:'#22c55e',borderWidth:1.6,pointRadius:0,tension:.2}},
  {{label:'공격형 바스켓',data:BT.basket,borderColor:'#a855f7',borderWidth:2.4,pointRadius:0,tension:.2}},
  {{label:'균형형 바스켓',data:BT.basket_bal,borderColor:'#22d3ee',borderDash:[2,3],borderWidth:1.6,pointRadius:0,tension:.2}},
  {{label:'SPY 국면타이밍(순수방어)',data:BT.spy_timed,borderColor:'#9ca3af',borderWidth:1.2,pointRadius:0,tension:.2}}]}},
  options:{{plugins:{{legend:{{labels:{{color:'#e5e7eb'}}}}}},scales:{{x:{{ticks:{{color:'#9ca3af',maxTicksLimit:12}},grid:{{display:false}}}},y:{{type:'logarithmic',ticks:{{color:'#9ca3af'}},grid:{{color:'#1f293755'}}}}}}}}}});}}
const DCA={json.dumps(dca_curves)};
if(DCA.dates&&document.getElementById('dcaChart')){{new Chart(dcaChart,{{type:'line',data:{{labels:DCA.dates,datasets:[
  {{label:'총 납입액(원금)',data:DCA.paid,borderColor:'#9ca3af',borderWidth:1.4,borderDash:[5,4],pointRadius:0}},
  {{label:'QQQ 적립',data:DCA.qqq_bh,borderColor:'#f59e0b',borderWidth:2.2,pointRadius:0,tension:.2}},
  {{label:'QQQ75/GLD25 적립',data:DCA.qqq_gld,borderColor:'#f472b6',borderWidth:2.4,pointRadius:0,tension:.2}},
  {{label:'SPY 적립',data:DCA.benchmark,borderColor:'#22c55e',borderWidth:1.6,pointRadius:0,tension:.2}},
  {{label:'공격형 적립',data:DCA.basket,borderColor:'#a855f7',borderWidth:2.4,pointRadius:0,tension:.2}},
  {{label:'균형형 적립',data:DCA.basket_bal,borderColor:'#22d3ee',borderDash:[2,3],borderWidth:1.6,pointRadius:0,tension:.2}}]}},
  options:{{plugins:{{legend:{{labels:{{color:'#e5e7eb'}}}}}},scales:{{x:{{ticks:{{color:'#9ca3af',maxTicksLimit:12}},grid:{{display:false}}}},y:{{ticks:{{color:'#9ca3af'}},grid:{{color:'#1f293755'}}}}}}}}}});}}
</script>
<footer style="margin-top:34px;padding:18px 0;border-top:1px solid #1f2937;color:#9ca3af;font-size:12px;line-height:1.8">
  ⚠ <b>교육·연구 목적입니다. 투자 권유가 아닙니다.</b> 모든 수치는 과거 백테스트이며 미래 수익을 보장하지 않습니다. 투자 판단과 그 결과의 책임은 전적으로 본인에게 있습니다.<br>
  데이터 출처: FRED(세인트루이스 연준) · Trading Economics · Yahoo Finance · Wikipedia(S&P500 구성). 방법론: NH투자증권 백찬규 센터장 4국면 로테이션 프레임 정량화.<br>
  기준일 {reg.get('as_of')} · 자동 갱신(월·주간).
</footer>
</body></html>"""
    out_path.write_text(html, encoding="utf-8")
    return out_path
