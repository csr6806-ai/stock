# [대시보드 2차 U10] Spacing density scale · section rhythm

## 카테고리
design_ui

## 선정 배경
섹션 간격·패딩이 제각각이라 스크롤 리듬과 밀도 감각이 들쭉날쭉하다.

## 기대 개선 효과
spacing 토큰으로 섹션 리듬을 맞춰 데스크톱·모바일 모두 읽기 흐름이 좋아진다.

## 미션
globals.css에 spacing density 토큰을 두고 shell/섹션/카드 리듬을 통일하라.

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
