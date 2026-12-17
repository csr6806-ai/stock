# [대시보드 7차 F34] Position row filters feed by name

## 카테고리
feature

## 선정 배경
포지션과 관련 이벤트를 연결하려면 검색을 수동으로 해야 한다.

## 기대 개선 효과
포지션 행 클릭으로 해당 종명 이벤트만 본다.

## 미션
포지션 행 클릭 시 개요 탭·이벤트 검색에 종목명을 넣고 피드를 갱신하라.

## 범위
- 대상: `csr6806-ai/stock` 의 FastAPI `dashboard/` 정본 (보조로 `web/` 버전 동기화 가능)
- admin N차 = FastAPI 대시보드 UI/기능 (트레이딩 전략 Drive 프롬프트 아님)

## 완료 기준
- [ ] 동작하는 UI/기능 + 데스크톱·모바일 깨짐 없음
- [ ] 종목코드·시크릿 미노출
- [ ] 테스트 또는 lint 통과
- [ ] changelog 기록 + 커밋/푸시 + PR + CI 그린 후 머지
- [ ] `dashboard/version.py` minor bump + 헤더 v 표기

## 하지 말 것
- 매매 전략·주문 로직 변경
- apple-shop 결제/쇼핑몰 이식
- 무관한 리팩터 대량 수행
