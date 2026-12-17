# [대시보드 D02] Event feed empty/loading · sticky filters · expand body

## 카테고리
uiux

## 선정 배경
이벤트 피드가 비어 있을 때 원인 안내가 빈약하고, 긴 body가 항상 펼쳐져 스캔이 어렵다. 카테고리 필터도 스크롤 시 사라진다.

## 기대 개선 효과
로딩·빈 상태·sync 안내가 명확해지고, body 접기/펼치기와 sticky 필터로 피드 탐색 속도가 오른다.

## 미션
이벤트 패널에 loading/empty CTA, sticky 카테고리 필터, body 2줄 접기+펼치기를 구현하라.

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
