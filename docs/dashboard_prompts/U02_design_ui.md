# [대시보드 U02/D06] Typography + CSS variable refresh

## 카테고리
design

## 선정 배경
현재 다크 블루 패널이 범용 AI 대시보드 톤에 가깝고, 타이포 계층이 약하다.

## 기대 개선 효과
브랜드형 타이포·고유 색 변수로 첫 화면 인지도가 높아지고 섹션 위계가 선명해진다.

## 미션
globals.css 색/타이포 변수를 teal-slate 분위기로 갱신하고 layout에 표현형 웹폰트를 연결하라. purple/glow/크림-세리프 클리셰 금지.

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
