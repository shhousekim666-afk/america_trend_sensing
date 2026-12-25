"""화면: 갱신 중단 경고, 데이터 한계 표시, 고정 비중 비교, 키보드 조작·대비."""
import inspect
import re

from ats import report
from ats.report import _headline_perf, _hy_note, _stale_banner, _tab_buttons

P = {"cagr": 0.095, "mdd": -0.34, "sharpe": 0.58}
SPY = {"cagr": 0.109, "mdd": -0.51, "sharpe": 0.64}
FIX = {"cagr": 0.113, "mdd": -0.43, "sharpe": 0.70, "equity_pct": 84}


def _valid(**kw):
    return {"strategy": {}, "pit": {"pit_strategy": {"basket": P, "SPY_benchmark": SPY, "fixed_mix": FIX}}, **kw}


def test_headline_compares_with_fixed_mix():
    html = _headline_perf(_valid())
    assert "주식 84%" in html and "11.3%" in html
    assert "바꾸지 않고" in html and "낮았" in html


def test_headline_discloses_short_credit_spread_history():
    assert "2023년 12월" in _hy_note("2023-12-26", "2006-01-31")
    assert _hy_note("1998-01-01", "2006-01-31") == ""
    assert "2023년 12월" in _headline_perf(_valid(hy_start="2023-12-26"))


def test_stale_banner_carries_build_time():
    html = _stale_banner("2026-12-25T00:00:00+00:00")
    assert 'data-built="2026-12-25T00:00:00+00:00"' in html and "hidden" in html and 'role="alert"' in html


def test_tabs_are_real_buttons():
    html = _tab_buttons()
    assert len(re.findall(r'<button[^>]*role="tab"[^>]*aria-controls=', html)) == 5
    assert html.count('aria-selected="true"') == 1


def test_low_contrast_gray_is_not_used_for_text():
    src = inspect.getsource(report)
    assert not re.search(r"(?<![-\w])color:\s*'?#6b7280", src)


def test_images_have_alt():
    src = inspect.getsource(report)
    assert all("alt=" in t for t in re.findall(r"<img [^>]*>", src))
