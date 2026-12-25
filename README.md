# America Trend Sensing — 미국 경기 국면 센싱 & 투자 신호 대시보드

NH 백찬규 센터장의 **선행/동행/후행 → 4국면(회복·성장·둔화·침체) 로테이션** 방법론을 정량화한 매크로 국면 판정 + 투자 신호 시스템. 매월 자동 갱신되어 GitHub Pages 대시보드로 배포됩니다.

> ⚠️ **교육·연구용입니다. 투자 권유가 아닙니다.** 대시보드에서 거래비용·무위험수익률을 반영한 백테스트를 실행 시점의 데이터로 다시 계산합니다. 공격형·균형형 바스켓과 SPY의 CAGR·MDD·Sharpe 비교는 대시보드 검증 탭의 최신 결과를 기준으로 확인하세요. **발표 당시 데이터(PIT) 기준 성과가 대표 수치**이며, 나중에 수정된 데이터로 계산한 결과는 그보다 낙관적입니다. 백테스트 수익의 상당 부분은 가격 추세추종에서 오며(선행축에 주가 포함) 순수 매크로 알파는 제한적입니다. 단독 매매신호로 쓰지 말고 전술적 자산배분(TAA)의 비중·틸트 다이얼로 사용하세요.

## 무엇을 하나
1. **국면 판정** — FRED(과거 시계열) + Trading Economics(현재값·예측) 매크로 지표 → 3축 확산지수 → 4국면 + 신뢰도
2. **자산배분** — 확정 국면(3개월, 침체는 2개월 지속)의 ETF 바스켓. 화면의 비중 = 백테스트한 비중. 섹터·종목은 권고와 분리된 참고 탭
3. **검증** — NBER 침체 대비 정량검증(precision/recall) + 전략 백테스트 vs SPY(비용·리스크 차감)
4. **대시보드** — 탭형 HTML(대시보드 / 지표 / 검증 / 참고 / 설명)

자세한 설계는 [지침.md](지침.md), 기술 문서는 [pipeline/README.md](pipeline/README.md).

## 로컬 실행
```bash
cd pipeline
python3 -m venv --system-site-packages .venv
./.venv/bin/pip install -r requirements.txt
./.venv/bin/python -m ats.cli update     # 수집→국면→추천→리포트 일괄
open report.html
```
개별 명령: `collect · regime · recommend · evaluate · strategy · backtest · report`

## 주기 업데이트 + 배포 (GitHub Actions → Pages)
`.github/workflows/update.yml` 이 자동 처리:
- **매월 25일**(데이터 발표 후) 국면 갱신 + **매주 월요일** 가격/추천 갱신 (cron)
- 파이프라인 실행 → `report.html` 생성 → **GitHub Pages 로 배포**
- 수동 실행: Actions 탭 → Run workflow
- 데이터 누락 시: 핵심 지표·가격이 빠지면 배포를 멈추고 직전 대시보드를 유지합니다. Trading Economics 현재값 같은 보조 데이터만 빠지면 배포는 하고 `notify` 작업을 실패로 표시합니다.

### 최초 설정
1. 이 저장소를 GitHub 에 push
2. **Settings → Pages → Source = "GitHub Actions"** 로 지정
3. Actions 탭에서 워크플로 1회 수동 실행 → 발행되는 Pages URL 에서 대시보드 확인

> 무료 계정은 **public 저장소**에서만 Pages 가 동작합니다(private 은 유료 플랜 필요).

## 데이터 소스
- **FRED**(키 불필요): 과거 매크로 시계열 13종
- **Trading Economics**(`ko.tradingeconomics.com`): 현재값·예측치·차트
- **yfinance**: 지수/섹터 ETF·개별종목
- **Wikipedia**: S&P500 구성종목·GICS

운영 MariaDB 사용 시 `export DATABASE_URL="mysql+pymysql://..."` (기본 SQLite).
trading_america(별도 프로젝트)가 있으면 종목선별을 펀더멘털 3팩터로 강화(없으면 모멘텀+시총 폴백).
