# [대시보드 F01/D11] Pause polling + manual refresh + sync age

## 카테고리
feature

## 선정 배경
4초 폴링을 멈출 수 없고 수동 새로고침이 없어 조사 중 화면이 계속 바뀐다.

## 기대 개선 효과
일시정지·수동 갱신·동기 경과 표시로 조사·디버깅 UX가 안정된다.

## 미션
헤더에 Pause/Resume, Refresh, sync age 배지를 추가하고 pause 시 interval을 멈춰라.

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
