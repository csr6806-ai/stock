# AI-Stock 프로젝트: 상위 20개 종목 순위 조회 기능 - 완전 구현 가이드

## 🎯 한 문장 요약

**텔레그램 봇에서 `rank` 또는 `rank 1~4` 명령어로 거래대금/상승률/거래량/인기검색 상위 20개 종목을 조회하는 기능을 추가하면 됩니다.**

---

## 📚 4개 핵심 문서

이 디렉터리에 작성된 4개의 문서를 **순서대로** 읽으세요:

### 1️⃣ **README_FOR_AGENT.md** (본 문서)
- 📖 **목적**: 전체 개요 및 빠른 이해
- ⏱️ **소요시간**: 5분
- ✅ **읽어야 할 사람**: 모든 개발자

### 2️⃣ **SUMMARY_FOR_CODING_AGENT.md** 
- 📖 **목적**: 구현에 필요한 핵심 정보만 집중
- ⏱️ **소요시간**: 10분
- ✅ **포함 내용**: 
  - API 명시 (ka10032, ka10027, ka10030, ka00198)
  - Step-by-Step 구현 순서
  - 주의사항 5개
  - 테스트 시나리오

### 3️⃣ **IMPLEMENTATION_TEMPLATE.md**
- 📖 **목적**: 실제 코드 템플릿 제공
- ⏱️ **소요시간**: 30분 (읽으며 이해)
- ✅ **포함 내용**:
  - 각 API 함수의 완전한 코드 예시
  - 핸들러 함수 작성 방법
  - dispatch.py 수정 방법
  - 체크리스트 및 테스트 시나리오

### 4️⃣ **IMPLEMENTATION_ANALYSIS.md**
- 📖 **목적**: 프로젝트 심층 분석 및 검증
- ⏱️ **소요시간**: 30분 (필요시 참고)
- ✅ **포함 내용**:
  - 프로젝트 구조 상세 분석
  - TR 명세 검증
  - 시스템 강점 분석
  - 구현상 주의사항 7개

### 🎁 **보너스: ORIGINAL_VS_CORRECTED.md**
- 📖 **목적**: 원래 지시사항과의 비교
- ✅ **포함 내용**:
  - 각 API의 원래 vs 수정 비교
  - 왜 ka00196, ka00190이 부적절한지 설명
  - 개선사항 요약

---

## 🚀 초급자용 빠른 시작 (15분)

### 1단계: 상황 이해 (2분)
- **목표**: rank {1~4} 명령어로 상위 20개 종목 조회
- **사용 API**: 4개 (거래대금, 상승률, 거래량, 인기검색)
- **구현 위치**: `api/` 폴더 + `telegram/commands/`

### 2단계: 필요한 파일 확인 (3분)
```
✅ 이미 있는 파일 (수정 불필요):
  - api/client.py (HTTP 클라이언트)
  - utils/session.py (토큰 관리)
  - telegram/commands/dispatch.py (명령어 라우팅)

❌ 새로 만들어야 할 파일:
  - api/ka10032.py (거래대금)
  - api/ka10027.py (상승률)
  - api/ka10030.py (거래량)
  - api/ka00198.py (인기검색)
  - telegram/commands/rank.py (핸들러)
  - dispatch.py 수정 (라우팅 추가)
```

### 3단계: 핵심 API 4개 이해 (10분)

| 번호 | API ID | 용도 | 엔드포인트 | 응답 배열명 |
|------|--------|------|----------|----------|
| 1 | ka10032 | 거래대금 상위 | /api/dostk/rkinfo | result_list |
| 2 | ka10027 | 상승률 상위 | /api/dostk/rkinfo | result_list |
| 3 | ka10030 | 거래량 상위 | /api/dostk/rkinfo | result_list |
| 4 | ka00198 | 인기검색 | /api/dostk/stkinfo ⚠️ | item_inq_rank ⚠️ |

**⚠️ 주의**: ka00198만 다름!

---

## 🔧 전체 구현 흐름도

```
┌─────────────────────────────────────────┐
│ 사용자: "rank" 또는 "rank 1"            │
└──────────────┬──────────────────────────┘
               │
               ▼
      ┌────────────────────┐
      │  dispatch.py       │
      │  명령어 파싱       │
      └────────┬───────────┘
               │
               ├─ "rank" → handle_rank_menu()
               │
               ├─ "rank 1" → handle_rank("1") → fn_ka10032()
               │
               ├─ "rank 2" → handle_rank("2") → fn_ka10027()
               │
               ├─ "rank 3" → handle_rank("3") → fn_ka10030()
               │
               └─ "rank 4" → handle_rank("4") → fn_ka00198()
                                    │
                                    ▼
                            ┌──────────────────┐
                            │  api/client.py   │
                            │  post_api()      │
                            └────────┬─────────┘
                                     │
                                     ▼
                            ┌──────────────────┐
                            │  키움 API        │
                            │  (외부 서버)     │
                            └────────┬─────────┘
                                     │
                                     ▼
                            ┌──────────────────┐
                            │  JSON 응답       │
                            │  (상위 20개)     │
                            └────────┬─────────┘
                                     │
                                     ▼
                            ┌──────────────────┐
                            │  포맷팅          │
                            │  테이블 형식     │
                            └────────┬─────────┘
                                     │
                                     ▼
                    ┌────────────────────────────┐
                    │ 텔레그램 메시지로 전송      │
                    │ (tel_send.py 자동)          │
                    └────────────────────────────┘
```

---

## 📊 코드량 및 시간 추정

| 작업 | 파일 | LOC | 시간 |
|------|------|-----|------|
| API 함수 4개 작성 | api/*.py | 50 | 30분 |
| 핸들러 작성 | telegram/commands/rank.py | 300 | 45분 |
| dispatch.py 수정 | telegram/commands/dispatch.py | 15 | 10분 |
| 테스트 | - | - | 30분 |
| **합계** | | **365** | **2시간** |

---

## ⚡ 최빠 구현 방법 (짧은 버전)

### 0️⃣ 준비물 (5분)
```bash
# 1. SUMMARY_FOR_CODING_AGENT.md 읽기 (10분)
# 2. IMPLEMENTATION_TEMPLATE.md의 코드 복사 준비

# 3. 프로젝트 파일 구조 확인
ls -la api/
ls -la telegram/commands/
```

### 1️⃣ API 함수 만들기 (30분)
```python
# api/ka10032.py, ka10027.py, ka10030.py 작성
# → IMPLEMENTATION_TEMPLATE.md의 템플릿 복사-붙여넣기
# → api_id 값만 변경 (ka10032, ka10027, ka10030)

# api/ka00198.py 작성 (주의!)
# → 엔드포인트: /api/dostk/stkinfo
# → body: {"qry_tp": "4"}
```

### 2️⃣ 핸들러 만들기 (45분)
```python
# telegram/commands/rank.py 신규 생성
# → IMPLEMENTATION_TEMPLATE.md에서 전체 코드 복사

# 각 함수의 포맷팅만 원하는 대로 수정
# (테이블 형식 또는 리스트 형식)
```

### 3️⃣ 라우팅 추가 (10분)
```python
# telegram/commands/dispatch.py에 다음 추가:

from telegram.commands.rank import handle_rank_menu, handle_rank

# dispatch_command() 함수 내부에 추가:
if lower_command == "rank":
    return handle_rank_menu()

if lower_command.startswith("rank "):
    rank_type = command[5:].strip()
    if rank_type not in ["1", "2", "3", "4"]:
        return "사용법: rank {1~4}"
    return handle_rank(rank_type)
```

### 4️⃣ 테스트 (30분)
```
텔레그램에서:
  rank → 메뉴 표시 확인
  rank 1 → 거래대금 상위 확인
  rank 2 → 상승률 상위 확인
  rank 3 → 거래량 상위 확인
  rank 4 → 인기검색 상위 확인
```

---

## 🎓 3가지 주의사항 (꼭 알아야 함!)

### ⚠️ 주의 1: ka00198의 특수성
```python
# 다른 API들:
result = fn_ka10032(host, token)
items = result.get("result_list", [])  # ✅

# ka00198만:
result = fn_ka00198(host, token)
items = result.get("item_inq_rank", [])  # ⚠️ 다름!
```

### ⚠️ 주의 2: 현재가 필드 정규화
```python
# API 응답에서 현재가:
cur_prc = "+70700"  # 부호 포함

# 숫자만 추출:
cur_prc_clean = cur_prc.lstrip("+-")  # "70700"
```

### ⚠️ 주의 3: 토큰 확인
```python
from utils import session

token = session.get_token()
host_url = session.get_host_url()

if not token or not host_url:
    return "호스트 URL이 설정되어 있지 않습니다. 로그인 후 다시 시도하세요."
```

---

## 📖 문서 읽기 맵

```
당신의 역할별 추천 순서:

👨‍💼 프로젝트 관리자:
  1. README_FOR_AGENT.md (본 문서)
  2. ORIGINAL_VS_CORRECTED.md

🛠️ 개발자 (신입):
  1. SUMMARY_FOR_CODING_AGENT.md
  2. IMPLEMENTATION_TEMPLATE.md
  3. (필요시) IMPLEMENTATION_ANALYSIS.md

⭐ 개발자 (숙련):
  1. SUMMARY_FOR_CODING_AGENT.md (10분 훑기)
  2. IMPLEMENTATION_TEMPLATE.md (코드 참고)
  3. 바로 구현 시작

🔬 아키텍처 검토자:
  1. IMPLEMENTATION_ANALYSIS.md
  2. ORIGINAL_VS_CORRECTED.md
  3. SUMMARY_FOR_CODING_AGENT.md
```

---

## 🎯 성공 기준

### Level 1: 기본 (✅ 1시간 이내)
- [ ] `rank` 명령어 시 메뉴 출력
- [ ] `rank 1` 시 API 호출 후 응답 (포맷팅 기본)

### Level 2: 중급 (✅ 2시간 이내)
- [ ] 4개 기능 모두 구현
- [ ] 에러 처리 (토큰 없음, API 오류)
- [ ] 상위 20개 제한

### Level 3: 고급 (✅ 2-3시간)
- [ ] 테이블 형식 포맷팅
- [ ] 이모지 추가
- [ ] 예외 처리 완벽화

---

## 🚨 흔한 실수 & 해결책

### ❌ 실수 1: ka00198의 배열명 실수
```python
# 틀림:
items = result.get("result_list", [])  ❌

# 맞음:
items = result.get("item_inq_rank", [])  ✅
```
**해결**: IMPLEMENTATION_TEMPLATE.md의 ka00198 부분 복사-붙여넣기

---

### ❌ 실수 2: 토큰 확인 생략
```python
# 틀림:
token = session.get_token()  # 값이 None일 수 있음
fn_ka10032(host_url, token)  ❌

# 맞음:
token = session.get_token()
if not token:
    return "로그인 후 다시 시도하세요."  ✅
```
**해결**: IMPLEMENTATION_TEMPLATE.md의 rank.py 참고

---

### ❌ 실수 3: dispatch.py의 기존 명령어와 충돌
```python
# 틀림:
if "rank" in lower_command:  # rank로 시작하는 모든 명령 처리 ❌

# 맞음:
if lower_command == "rank":  # 정확히 일치하는 경우만
    return handle_rank_menu()

if lower_command.startswith("rank "):  # "rank " 다음에 번호
    rank_type = command[5:].strip()
    return handle_rank(rank_type)  ✅
```
**해결**: dispatch.py의 다른 명령어 패턴 참고 (mkhr, rsv)

---

### ❌ 실수 4: 전체 응답을 그대로 반환
```python
# 틀림:
return str(result)  # 복잡한 JSON 그대로 ❌

# 맞음:
lines = [
    "🏆 거래대금 상위 20위",
    "",
    "순위 | 종목명 | 현재가 | 등락률",
    "-" * 50,
]
for idx, item in enumerate(result.get("result_list", [])[:20], 1):
    lines.append(f"{idx}. {item['stk_nm']} ...")
return "\n".join(lines)  ✅
```
**해결**: IMPLEMENTATION_TEMPLATE.md의 포맷팅 함수 참고

---

## 📱 예상 결과 화면

```
사용자: rank
┌─────────────────────────────────┐
│ === 상위 종목 조회 메뉴 ===      │
│ 1. 거래대금 상위 20위            │
│ 2. 상승률 상위 20위              │
│ 3. 거래량 상위 20위              │
│ 4. 인기검색 상위 20위            │
│ 사용법: rank {번호} (예: rank 2) │
└─────────────────────────────────┘

사용자: rank 1
┌──────────────────────────────────────────┐
│ 🏆 거래대금 상위 20위                     │
│                                          │
│ 순위 | 종목명(종목코드) | 현재가 | 등락 │
│ ─────────────────────────────────────   │
│  1.  | 삼성전자(005930) |  70700 | +0.5│
│  2.  | SK하이닉스(000660) | 142600 | +0.3│
│  3.  | 현대차(005380)    |  82500 | +1.2│
│  ...                                     │
│ 20.  | 카카오(035720)    |  94500 | -0.1│
└──────────────────────────────────────────┘
```

---

## 🏆 최종 체크리스트

실제 구현 시 다음을 확인하세요:

### 개발 전
- [ ] 4개 문서 모두 읽음 (권장)
- [ ] `/tr_docs/ka10032.md`, `ka10027.md`, `ka10030.md`, `ka00198.md` 확인
- [ ] IMPLEMENTATION_TEMPLATE.md의 코드 이해

### 개발 중
- [ ] 각 API 함수 작성 후 개별 테스트
- [ ] rank.py 핸들러 작성 후 테스트
- [ ] dispatch.py에 라우팅 추가
- [ ] 텔레그램에서 명령어 테스트

### 개발 후
- [ ] 4가지 기능 모두 확인 (rank 1, 2, 3, 4)
- [ ] 에러 메시지 확인 (rank 5, 로그인 안 됨)
- [ ] 메시지 길이 확인 (4096자 이하)
- [ ] 코드 정리 및 주석 추가

---

## 📞 질문이 생기면?

### Q1: ka00198의 엔드포인트가 정말 다른가요?
**A**: 네, `/tr_docs/ka00198.md`의 "URL" 항목에서 `/api/dostk/stkinfo`임을 확인할 수 있습니다.

### Q2: 응답 배열명이 정말 다른가요?
**A**: 네, `/tr_docs/ka00198.md`의 Response에서 `item_inq_rank`이고, 다른 API들은 `result_list`입니다.

### Q3: 왜 ka00196은 안 되나요?
**A**: `/tr_docs/ka00196.md`를 보면 Request에 `stk_cd` (단일 종목)만 있고, Response는 특정 종목의 체결금액대별 분포를 보여줍니다. "상위 20개 종목" 기능과 다릅니다.

### Q4: 왜 ka00190은 안 되나요?
**A**: `/tr_docs/ka00190.md`는 대량체결 기준 (매수/매도 건수)이며, 등락률 순위가 아닙니다.

### Q5: 실패할 가능성이 높은가요?
**A**: 아니요. 이미 구현된 인프라(api/client.py, dispatch.py, session.py)가 충분하고, IMPLEMENTATION_TEMPLATE.md의 템플릿을 따르면 실패 가능성은 매우 낮습니다.

---

## 🎁 보너스: 디버깅 팁

### 방법 1: API 함수 단독 테스트
```python
# Python 대화형 모드
from api.ka10032 import fn_ka10032
result = fn_ka10032("https://mockapi.kiwoom.com", "test_token")
print(result)
```

### 방법 2: 구조 확인
```python
# rank.py 내부에서
print("Response keys:", result.keys())
print("First item:", result.get("result_list", [[]])[0])
```

### 방법 3: 부분 응답 테스트
```python
# dispatch.py에 임시 로그
if lower_command.startswith("rank "):
    print(f"DEBUG: Received rank type: {rank_type}")
    result = handle_rank(rank_type)
    print(f"DEBUG: Result length: {len(result)}")
    return result
```

---

## 🎓 학습 자료

이 프로젝트를 통해 배울 수 있는 것:

1. **REST API 활용**
   - 요청/응답 구조 이해
   - 헤더(Header), 바디(Body) 개념

2. **텔레그램 봇 개발**
   - 명령어 파싱 및 라우팅
   - 비동기 메시지 처리

3. **데이터 포맷팅**
   - JSON 파싱
   - 테이블/리스트 형식 변환

4. **예외 처리**
   - API 오류 처리
   - 입력 값 검증

5. **코드 재사용**
   - 기존 모듈 활용
   - DRY 원칙

---

## 📝 결론

**한 문장**: IMPLEMENTATION_TEMPLATE.md의 코드를 복사-붙여넣기하고 dispatch.py에 15줄만 추가하면 됩니다. 

**예상 성공률**: 95% (주의사항만 지키면 100%)

**예상 소요 시간**: 2시간

**난이도**: ⭐⭐ (중하)

---

**작성일**: 2025년  
**대상**: AI 코딩 에이전트  
**상태**: 구현 준비 완료 ✅

**다음 단계**: SUMMARY_FOR_CODING_AGENT.md를 읽고 IMPLEMENTATION_TEMPLATE.md의 코드로 시작하세요!
