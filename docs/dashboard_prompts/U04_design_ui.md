# [대시보드 U04/D08] Unified status tokens + panel depth

## 카테고리
design

## 선정 배경
피드 카테고리·복기 칩·경고 색이 제각각이라 상태 의미가 흩어진다.

## 기대 개선 효과
BUY/SELL/STOP/경고 토큰이 전 화면에서 일관되어 판독 오류가 줄어든다.

## 미션
status token CSS 유틸을 통일하고 panel depth(경계·배경 레이어)를 정리하라.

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
