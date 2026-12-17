# [대시보드 D03] Positions sort by PnL · status filter · denser rows

## 카테고리
uiux

## 선정 배경
포지션 테이블이 등록 순 고정이라 손실 종목을 빨리 찾기 어렵고, status 필터가 없다.

## 기대 개선 효과
PnL 정렬·상태 필터로 위험 포지션을 즉시 찾고, 행 밀도로 한 화면에 더 많은 종목을 본다.

## 미션
감시 포지션에 PnL 정렬 토글, status 필터 칩, 밀도 높은 행 스타일을 추가하라. 종목명만 표시.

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
