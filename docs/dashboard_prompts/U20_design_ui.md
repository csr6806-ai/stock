# [대시보드 4차 U20] Status chip tone rails · table hairlines

## 카테고리
design_ui

## 선정 배경
복기 status 칩이 톤 구분이 약해 판정 스캔이 느리다.

## 기대 개선 효과
톤 레일과 테이블 hairline으로 판정 스캔을 빠르게 한다.

## 미션
status 칩에 ok/warn/bad 레일과 테이블 hairline 스타일을 적용하라.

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
