"""미국(해외) 주식 전용 모듈 — 국내 trading/watch 와 완전 분리.

설계 (단계적 확장)
  Phase 1 (현재): 관심종목 CRUD · 영웅문 Global 그룹 조회/가져오기 · 현재가 · 일봉 기술 스크리닝
  Phase 2 (예정): 미국 전용 점수(수급·시황은 미국 지수 기준), AI 뉴스
  Phase 3 (예정): 주문(ust20000/ust20001) · 자동매수/매도 — 국내 auto/buy 와 별도 명령·잔고

금지
  - 국내 ka* TR · 코스피/코스닥 시황 · entry_guard(국내 호가) 를 미국 경로에 재사용하지 않음
  - telegram/ 에 API 호출을 직접 두지 않음 (overseas/ · api/usa* 만)

TR
  현재가 usa20100 · 일봉 usa06012 · 관심그룹 usa20200/usa20201
  상세 명세는 /tr_docs/{api_id}.md
"""
