# [대시보드 3차 F13] Next poll countdown badge

## 카테고리
feature

## 선정 배경
다음 폴링까지 남은 시간이 안 보여 pause/재개 타이밍을 짐작하기 어렵다.

## 기대 개선 효과
카운트다운으로 동기 주기와 pause 상태를 명확히 본다.

## 미션
헤더에 다음 폴링까지 초 카운트다운 배지를 표시하고 pause 시 멈춘다.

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
