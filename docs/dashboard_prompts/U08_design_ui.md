# [대시보드 2차 U08] Feed category badges · enter motion

## 카테고리
design_ui

## 선정 배경
피드 항목이 왼쪽 선만으로 구분되고 등장 모션이 없어 갱신 감각이 약하다.

## 기대 개선 효과
카테고리 배지와 짧은 enter 모션으로 피드 판독·live 감각을 높인다.

## 미션
피드에 카테고리 배지와 prefers-reduced-motion을 존중하는 enter 모션을 추가하라.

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
