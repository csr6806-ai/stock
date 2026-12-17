# [대시보드 4차 F20] Scroll-to-top FAB on long overview

## 카테고리
feature

## 선정 배경
개요 탭을 길게 스크롤한 뒤 상단 KPI로 돌아가기 번거롭다.

## 기대 개선 효과
상단으로 FAB로 장중 스크롤 복귀를 단축한다.

## 미션
개요 탭에서 일정 스크롤 후 상단으로 FAB를 표시하라.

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
