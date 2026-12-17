# [대시보드 F03/D13] Copy review summary / download review JSON

## 카테고리
feature

## 선정 배경
복기 요약을 텔레그램·노트에 옮기려면 화면을 수동 복사해야 한다.

## 기대 개선 효과
한 번의 복사/다운로드로 복기 공유·아카이빙이 가능하다.

## 미션
복기 탭에 summary_lines 복사 버튼과 review JSON 다운로드를 추가하라. 종목코드 미포함 확인.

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
