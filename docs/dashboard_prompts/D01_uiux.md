# [대시보드 D01] Sticky header · relative as_of · accessible tabs

## 카테고리
uiux

## 선정 배경
대시보드 헤더가 스크롤과 함께 사라지고, as_of가 ISO 문자열만 보여 신선도를 한눈에 알기 어렵다. 탭도 버튼 나열이라 키보드·스크린리더 탐색이 약하다.

## 기대 개선 효과
스크롤 중에도 봇 상태·갱신 시각을 유지하고, ‘방금/N분 전’으로 데이터 신선도를 즉시 파악하며, 탭을 키보드로 전환할 수 있다.

## 미션
web/ 대시보드에 sticky 헤더, relative as_of 표시, role=tablist 접근성 탭을 적용하라. 종목코드 노출 금지. PR·changelog 후 머지까지.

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
