# [대시보드 2차 F10] URL deep-link tab · days · category

## 카테고리
feature

## 선정 배경
특정 복기·필터 화면을 북마크하거나 공유할 URL이 없다.

## 기대 개선 효과
쿼리 파라미터로 탭·일수·카테고리를 공유·복원할 수 있다.

## 미션
?tab=&days=&cat= 를 읽고 쓰며 상태 변경 시 URL을 동기화하라. 종목코드 미포함.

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
