# [대시보드 4차 F18] Feed relative · absolute time toggle

## 카테고리
feature

## 선정 배경
피드 시각이 절대시각만이라 방금 난 이벤트 판별이 느리다.

## 기대 개선 효과
상대/절대 시각 전환으로 신선도를 빠르게 읽는다.

## 미션
피드 타임스탬프 상대·절대 토글과 prefs 저장을 추가하라.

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
