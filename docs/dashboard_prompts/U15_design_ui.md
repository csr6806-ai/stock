# [대시보드 3차 U15] Feed density compact · comfortable

## 카테고리
design_ui

## 선정 배경
피드 행 간격이 고정이라 장중 고밀도 스캔과 여유 읽기를 전환할 수 없다.

## 기대 개선 효과
밀도 토글로 피드 스캔 속도를 상황에 맞게 조절한다.

## 미션
피드 밀도 compact/comfortable 토글과 CSS 밀도 클래스를 추가하라.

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
