"""수집 단계 회귀 테스트 — 네트워크 없이 HTML 파싱과 실패 등급만 검증."""
import pytest

from ats import cli, collect, recommend, regime, report
from ats.sources.tradingeconomics import parse_headline

SUMMARY = """<table><thead><tr><th></th><th> 실제</th><th> 이전</th><th> 최고</th><th> 최저</th></tr></thead>
<tbody><tr><td></td><td>{}</td><td>{}</td><td>77.50</td><td>2.50</td></tr></tbody></table>"""
CALENDAR = """<table id="calendar"><tbody>
<tr><td id="reference"> Oct </td><td id="actual"> 4.1% </td></tr>
<tr><td id="reference"> Nov </td><td id="actual"> 4% </td></tr>
<tr><td id="reference"> Dec </td><td id="actual"> </td></tr></tbody></table>"""


def _page(meta, body=""):
    return (f'<html><head><meta id="metaDesc" name="description" content="{meta}"></head><body>{body}'
            "<script>TEForecast = []; TEForecast =   [4.10,4.30];</script></body></html>")


def test_headline_reads_table_not_prose():
    # 2026-12: 문장 단위가 '%' → '퍼센트' 로 바뀌어 배포가 멈춘 사례
    out = parse_headline(_page("실업률은 2026년 10월 4.10퍼센트에서 11월 4퍼센트로 하락했다.",
                               CALENDAR + SUMMARY.format("4.00", "4.10")))
    assert (out["latest_value"], out["latest_period"], out["forecast"]) == (4.0, "11월", "[4.10,4.30]")


def test_headline_when_prose_spells_out_numbers():
    out = parse_headline(_page("2026년 10월 오십오 점 오십 포인트에서 11월 오십오 점 사십 포인트로",
                               SUMMARY.format("55.40", "55.50")))
    assert (out["latest_value"], out["latest_period"]) == (55.4, "11월")


def test_headline_falls_back_to_calendar_then_prose():
    assert parse_headline(_page("", CALENDAR))["latest_value"] == 4.0
    assert parse_headline(_page("10월 4.10퍼센트에서 11월 4퍼센트로"))["latest_value"] == 4.0


def test_headline_unreadable_is_none():
    assert parse_headline(_page("값 없음"))["latest_value"] is None
    assert parse_headline("")["latest_value"] is None


def test_missing_core_indicator_blocks_deploy():
    assert collect._missing_level({"core": True}) == "CRITICAL"
    assert collect._missing_level({"core": False}) == "DEGRADED"


@pytest.mark.parametrize("level,code", [("CRITICAL", 1), ("DEGRADED", 2), ("WARN", None)])
def test_update_exit_code(monkeypatch, level, code):
    monkeypatch.setattr(collect, "run_all", lambda: [{"level": level, "where": "x", "msg": "m"}])
    monkeypatch.setattr(regime, "persist_history", lambda: 0)
    monkeypatch.setattr(recommend, "recommend", lambda: {})
    monkeypatch.setattr(report, "build", lambda: None)
    if code is None:
        cli.cmd_update()
    else:
        with pytest.raises(SystemExit) as e:
            cli.cmd_update()
        assert e.value.code == code
