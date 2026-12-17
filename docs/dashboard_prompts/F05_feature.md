# [대시보드 F05/D15] Briefing drawer: expand briefing + SCHEDULE events

## 카테고리
feature

## 선정 배경
latest_briefing이 KPI 한 칸에 잘려 전체 브리핑·관련 스케줄 이벤트를 보기 어렵다.

## 기대 개선 효과
브리핑 전문과 관련 SCHEDULE 이벤트를 한 드로어에서 읽어 장중 판단이 빨라진다.

## 미션
브리핑 KPI/strip에서 드로어/패널을 열어 전문+최근 SCHEDULE 이벤트를 보여라. ESC·오버레이 클릭으로 닫기.

## 범위
- 대상: `csr6806-ai/stock` 의 `web/` 대시보드 (필요 시 `dashboard/`·`utils/supabase_sync.py` API 계약만 최소 확장)
- admin N차 = 웹 대시보드 UI/기능 (트레이딩 전략 Drive 프롬프트 아님)

## 완료 기준
- [ ] 동작하는 UI/기능 + 데스크톱·모바일 깨짐 없음
- [ ] 종목코드·시크릿 미노출
- [ ] 테스트 또는 lint 통과
- [ ] changelog 기록 + 커밋/푸시 + PR + CI 그린 후 머지
- [ ] 큐 상태 파일에서 본 항목을 done으로 갱신

## 하지 말 것
- 매매 전략·주문 로직 변경
- apple-shop 결제/쇼핑몰 이식
- 무관한 리팩터 대량 수행
