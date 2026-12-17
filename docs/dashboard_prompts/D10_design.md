# [대시보드 D10] Motion: tab crossfade · live pulse · feed enter

## 카테고리
design

## 선정 배경
탭 전환·폴링 갱신이 정적 교체라 살아 있는 모니터링 느낌이 부족하다.

## 기대 개선 효과
의도적 2~3개 모션으로 계층과 ‘live’ 감각을 주되 산만하지 않게 유지한다.

## 미션
탭 콘텐츠 crossfade, polling live pulse, 피드 아이템 enter 모션을 prefers-reduced-motion 포함해 추가하라.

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
