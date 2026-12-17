# [대시보드 U01/D05] Mobile compact shell · bottom tabs · touch targets

## 카테고리
uiux

## 선정 배경
모바일에서 상단 탭·헤더가 세로 공간을 많이 쓰고 터치 타깃이 작다.

## 기대 개선 효과
작은 화면에서 콘텐츠 비율이 늘고, 하단 탭·큰 터치 영역으로 한 손 조작이 쉬워진다.

## 미션
≤720px에서 bottom tab bar, compact header, 최소 44px 터치 타깃을 적용하라. 데스크톱 레이아웃은 유지.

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
