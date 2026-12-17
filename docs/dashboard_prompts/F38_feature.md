# [대시보드 8차 F38] Hide empty review sections toggle

## 카테고리
feature

## 선정 배경
빈 복기 섹션이 공간을 차지한다.

## 기대 개선 효과
빈 섹션 숨기기로 유의미한 복기만 본다.

## 미션
복기 탭에 빈 섹션 숨김 토글을 두고 prefs에 저장하라.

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
