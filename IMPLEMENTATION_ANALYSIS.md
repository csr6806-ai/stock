# AI-Stock 프로젝트 - 상위 20개 종목 순위 조회 기능 구현 분석

## 📋 개요
본 문서는 사용자가 제시한 지시 사항의 **타당성 검증** 및 **실제 구현을 위한 상세한 기술 분석**을 담고 있습니다.

---

## 1️⃣ 프로젝트 구조 분석

### 1.1 디렉터리 구조
```
ai-stock/
├── api/                      # 키움 REST API 호출 함수들
│   ├── client.py            # HTTP 클라이언트 유틸리티 (post_api, collect_paged_results)
│   ├── au10001.py           # 접근토큰 발급
│   ├── ka00001.py           # 계좌번호조회
│   ├── ka10001.py           # 주식기본정보요청
│   ├── kt10000.py           # 주식 매수주문
│   └── ...
├── telegram/                 # 텔레그램 봇 관련
│   ├── listener.py          # 메시지 수신 및 처리 루프
│   ├── tel_send.py          # 텔레그램 메시지 전송
│   ├── commands/
│   │   ├── dispatch.py      # 명령어 라우팅 (메인 핵심)
│   │   ├── login.py
│   │   ├── mkhr.py
│   │   ├── rsv.py
│   │   └── ...
│   └── ...
├── utils/                    # 유틸리티
│   ├── session.py           # 세션 관리 (토큰, 모드, URL)
│   ├── settings.py          # 설정값 저장소
│   └── reservations.py      # 예약 주문 관리
├── tr_docs/                 # API 명세 문서 (230+개)
│   ├── ka00190.md          # 대량체결상위 (매수/매도 기준)
│   ├── ka00196.md          # 체결금액대별매매비중
│   ├── ka00198.md          # 실시간종목조회순위 (인기검색)
│   ├── ka10027.md          # 전일대비등락률상위요청
│   ├── ka10030.md          # 당일거래량상위요청
│   ├── ka10032.md          # 거래대금상위요청
│   └── ...
├── config/
│   └── config.py           # 설정 파일 (토큰, 챗 ID 등)
└── main.py                 # 진입점
```

---

## 2️⃣ 현재 시스템의 명령어 처리 흐름 분석

### 2.1 메시지 처리 흐름
```
텔레그램 메시지
    ↓
listener.py: listen_and_process()
    ├─ 메시지 수신 (getUpdates)
    └─ dispatch_command(text) 호출
         ↓
    dispatch.py: dispatch_command(text)
         ├─ 명령어 파싱 (정규식 또는 문자열)
         ├─ 조건문으로 라우팅
         └─ 적절한 핸들러 함수 호출
              ↓
    핸들러 함수 (handle_*) 반환
         ↓
    tel_send.py: send_message(reply)
```

### 2.2 기존 명령어 패턴 (dispatch.py에서)
```python
# 패턴 1: 정확히 일치하는 명령
if lower_command == "stts":
    return handle_stts()

# 패턴 2: 접두사 + 파라미터 분할
if lower_command.startswith("mkhr "):
    parts = command.split()
    return handle_mkhr(parts[1], parts[2])

# 패턴 3: 복잡한 서브 명령
if lower_command.startswith("rsv "):
    rest = command[4:].strip()
    if rest.lower() == "list":
        return handle_rsv_list()
    elif rest.startswith("once "):
        # ...
    elif rest.startswith("remove "):
        # ...
```

---

## 3️⃣ 요구 사항과 TR 매핑 검증

### ✅ 요구 사항 1: 거래대금 상위 20위
**지시 사항**: ka00196 또는 관련 순위 TR  
**실제 최적 API**: `ka10032` (거래대금상위요청)

| 항목 | 값 |
|------|-----|
| **API ID** | ka10032 |
| **API 명** | 거래대금상위요청 |
| **URL** | /api/dostk/rkinfo |
| **메서드** | POST |
| **응답** | result_list 배열에 상위 종목들 |

**응답 필드 확인**:
- `stk_cd`: 종목코드
- `stk_nm`: 종목명
- `cur_prc`: 현재가
- `trde_prica`: 거래대금
- `flu_rt`: 등락률

---

### ✅ 요구 사항 2: 상승률 상위 20위
**지시 사항**: ka00190  
**실제 최적 API**: `ka10027` (전일대비등락률상위요청)

| 항목 | 값 |
|------|-----|
| **API ID** | ka10027 |
| **API 명** | 전일대비등락률상위요청 |
| **URL** | /api/dostk/rkinfo |
| **메서드** | POST |

**응답 필드**:
- `stk_cd`, `stk_nm`, `cur_prc`, `flu_rt`: 등락률
- `pred_pre`: 전일대비

---

### ✅ 요구 사항 3: 거래량 상위 20위
**지시 사항**: ka00196 또는 관련 순위 TR  
**실제 최적 API**: `ka10030` (당일거래량상위요청)

| 항목 | 값 |
|------|-----|
| **API ID** | ka10030 |
| **API 명** | 당일거래량상위요청 |
| **URL** | /api/dostk/rkinfo |

---

### ✅ 요구 사항 4: 인기검색 상위 20위
**지시 사항**: 관련 관심종목/인기검색 관련 TR  
**실제 최적 API**: `ka00198` (실시간종목조회순위)

| 항목 | 값 |
|------|-----|
| **API ID** | ka00198 |
| **API 명** | 실시간종목조회순위 |
| **URL** | /api/dostk/stkinfo |
| **메서드** | POST |
| **Request Body** | `{"qry_tp": "4"}` (당일 누적 순위) |

**응답 필드**:
- `item_inq_rank`: 배열
- `stk_cd`, `stk_nm`, `bigd_rank`, `base_comp_chgr`

---

## 4️⃣ 현재 시스템의 강점 분석

### 4.1 ✅ 이미 구현된 요소들

| 요소 | 위치 | 상태 |
|------|------|------|
| HTTP 클라이언트 (post_api) | `api/client.py` | ✅ 완성 |
| 토큰 관리 | `utils/session.py` | ✅ get_token() 제공 |
| 명령어 디스패치 | `dispatch.py` | ✅ 라우팅 체계 완성 |
| 메시지 포맷팅 | `dispatch.py` 내 srch, report | ✅ 예제 존재 |
| 텔레그램 전송 | `tel_send.py` | ✅ 완성 |
| 페이지 처리 | `api/client.py` (collect_paged_results) | ✅ 연속조회 지원 |

### 4.2 ✅ 재사용 가능한 코드 패턴

#### 패턴 A: API 호출 + 결과 포맷팅 (dispatch.py 내 srch 명령)
```python
# 1. 호스트 URL 가져오기
host_url = session.get_host_url()

# 2. API 호출
result = fn_ka10001(host_url, stk_cd)

# 3. 반환값 체크
if result.get("return_code") != 0:
    return f"실패: {result.get('return_msg')}"

# 4. 응답 데이터 포맷팅
info = []
info.append(f"종목명: {result.get('stk_nm')} ({result.get('stk_cd')})")
return "\n".join(info)
```

#### 패턴 B: 명령어 파싱 (dispatch.py 내 mkhr 명령)
```python
if lower_command.startswith("mkhr "):
    parts = command.split()
    if len(parts) != 3:
        return "사용법: mkhr {시작시간} {종료시간}"
    return handle_mkhr(parts[1], parts[2])
```

---

## 5️⃣ 구현 계획 (상세)

### 📌 Step 1: API 함수 구현 (4개)

#### 1.1 거래대금 상위 (`api/ka10032.py`)
```python
# /tr_docs/ka10032.md 참조
def fn_ka10032(host: str, token: str) -> dict:
    """거래대금상위 상위 20개 조회"""
    body = {
        "crd_tp": "0",
        "stk_tp": "0",
        "trde_qty_tp": "0",
        "pric_tp": "0",
        "mac_tp": "0",
        "stex_tp": "3"  # 전체
    }
    result, _ = post_api(host, "/api/dostk/rkinfo", 
                        api_id="ka10032", token=token, body=body)
    return result
```

#### 1.2 상승률 상위 (`api/ka10027.py`)
#### 1.3 거래량 상위 (`api/ka10030.py`)
#### 1.4 인기검색 (`api/ka00198.py`)

---

### 📌 Step 2: 라우팅 핸들러 구현 (`telegram/commands/rank.py`)

```python
# rank 메뉴 표시
def handle_rank_menu() -> str:
    return """=== 상위 종목 조회 메뉴 ===
1. 거래대금 상위 20위
2. 상승률 상위 20위
3. 거래량 상위 20위
4. 인기검색 상위 20위
사용법: rank {번호} (예: rank 2)"""

# rank {번호} 처리
def handle_rank(rank_type: str) -> str:
    mapping = {
        "1": ("거래대금", fn_ka10032),
        "2": ("상승률", fn_ka10027),
        "3": ("거래량", fn_ka10030),
        "4": ("인기검색", fn_ka00198),
    }
    # ... API 호출 및 포맷팅
```

---

### 📌 Step 3: dispatch.py에 라우팅 추가

```python
# dispatch.py에 추가
if lower_command == "rank":
    return handle_rank_menu()

if lower_command.startswith("rank "):
    rank_type = command[5:].strip()
    if not rank_type.isdigit() or rank_type not in ["1", "2", "3", "4"]:
        return "사용법: rank {1~4} (예: rank 2)"
    return handle_rank(rank_type)
```

---

## 6️⃣ 구현상 주의사항

### ⚠️ 1. TR 명세 불일치 주의
**발견사항**: 지시 사항에서는 `ka00190` 참조를 권장하나, 실제로는:
- `ka00190`: **대량체결상위** (매수/매도 건수 기준) → 거래대금 순위에 적합하지 않음
- `ka10032`: **거래대금상위요청** → 정확한 API ✅

**→ 에이전트는 `/tr_docs` 디렉터리의 각 파일을 직접 검토하고, 응답 필드 구조로 판단해야 함**

---

### ⚠️ 2. 토큰 및 인증 헤더 관리
```python
# ✅ 올바른 방식 (현재 시스템)
from utils import session
token = session.get_token()
host_url = session.get_host_url()

# ❌ 잘못된 방식
# 하드코딩된 토큰 사용
```

---

### ⚠️ 3. 응답 데이터 필드명 주의

| 기능 | API | 응답 배열명 | 주의점 |
|------|-----|----------|--------|
| 거래대금/거래량 | ka10032/ka10030 | `result_list` | 단순 배열 |
| 인기검색 | ka00198 | `item_inq_rank` | ⚠️ 필드명 다름 |

---

### ⚠️ 4. 응답 데이터 구조 (20개 행 제한)

**ka10032, ka10027, ka10030**:
```json
{
    "result_list": [
        {
            "stk_cd": "005930",
            "stk_nm": "삼성전자",
            "cur_prc": "70700",
            "flu_rt": "+0.57",
            "trde_prica": "3,000,000"  // 거래대금 (백만원 단위)
        },
        // ... 최대 20개
    ],
    "return_code": 0
}
```

**ka00198**:
```json
{
    "item_inq_rank": [
        {
            "stk_cd": "005930",
            "stk_nm": "삼성전자",
            "bigd_rank": "1",
            "base_comp_chgr": "+0.57"
        },
        // ... 최대 20개
    ],
    "return_code": 0
}
```

---

### ⚠️ 5. 현재가 필드 주의

ka10032 응답에서 `cur_prc`는 **부호가 포함된 형식**:
```
"+70700" (상승 시)
"-70700" (하락 시)
"70700"  (보합 시)
```

→ 순수 숫자로 변환하려면 `cur_prc.lstrip('+-')` 필요

---

## 7️⃣ 에이전트를 위한 체크리스트

### 📝 구현 전 확인 사항

- [ ] `/tr_docs/ka10032.md`, `/tr_docs/ka10027.md`, `/tr_docs/ka10030.md`, `/tr_docs/ka00198.md` 문서 리뷰
- [ ] 각 API의 Request Body 필수/옵션 필드 확인
- [ ] 응답 `result_list` vs `item_inq_rank` 배열명 구분
- [ ] 상위 20개만 추출하는 로직 구현 여부 확인
- [ ] 토큰 유효성 체크 (`session.get_token()` 호출 시 None 체크)
- [ ] 에러 응답 처리 (`return_code != 0`)
- [ ] 메시지 포맷팅: 지나친 길이(> 4096자) 방지

### 🔧 구현 단계

1. **API 함수 4개 작성**
   - `api/ka10032.py`, `api/ka10027.py`, `api/ka10030.py`, `api/ka00198.py`
   - 각 함수는 `post_api()` 호출 후 응답 반환

2. **핸들러 함수 작성**
   - `telegram/commands/rank.py` 신규 작성
   - `handle_rank_menu()`: 메뉴 출력
   - `handle_rank(rank_type)`: 상위 20개 조회 및 포맷팅

3. **dispatch.py 수정**
   - `from telegram.commands.rank import handle_rank_menu, handle_rank` 추가
   - `rank` 및 `rank {번호}` 라우팅 추가

4. **테스트**
   - 각 API 호출 확인
   - 정상 응답 시 상위 20개 정렬 확인
   - 에러 응답 시 메시지 확인

---

## 8️⃣ 예상 출력 형식

### 메뉴 출력
```
=== 상위 종목 조회 메뉴 ===
1. 거래대금 상위 20위
2. 상승률 상위 20위
3. 거래량 상위 20위
4. 인기검색 상위 20위
사용법: rank {번호} (예: rank 2)
```

### 상위 20개 조회 결과 (rank 1: 거래대금 상위)
```
🏆 거래대금 상위 20위

순위 | 종목명          | 종목코드 | 현재가  | 등락률 | 거래대금
-----|-----------------|---------|--------|--------|----------
1    | 삼성전자       | 005930  | 70700  | +0.57% | 3,000,000
2    | SK하이닉스     | 000660  | 142600 | +0.28% | 2,500,000
...
```

---

## 9️⃣ 지시사항 평가 및 개선안

### ✅ 지시사항의 강점
1. ✅ 전체 개요가 명확함
2. ✅ `/tr_docs` 참조 지시로 명세 확인 강조
3. ✅ 구현 단계별 가이드 제시
4. ✅ 예외 처리 권장

### ⚠️ 개선 필요 부분
1. ❌ **ka00190 참조**: 실제로는 부적절 → `ka10027` (상승률), `ka10032` (거래대금)이 정확함
2. ❌ **ka00196 참조**: 단일 종목의 체결금액대별 비중 조회 → 순위 조회가 아님
3. ❌ **인기검색 관련 TR 명시 부족**: `ka00198` (실시간종목조회순위) 확인 필요

### 🔧 권장 수정 지시사항
```markdown
## 2. 기능별 TR 매핑 및 참조 문서

1. **거래대금 상위 20위**
   - 참조 문서: `/tr_docs/ka10032.md` (거래대금상위요청)
   
2. **상승률 상위 20위**
   - 참조 문서: `/tr_docs/ka10027.md` (전일대비등락률상위요청)
   
3. **거래량 상위 20위**
   - 참조 문서: `/tr_docs/ka10030.md` (당일거래량상위요청)
   
4. **인기검색 상위 20위**
   - 참조 문서: `/tr_docs/ka00198.md` (실시간종목조회순위)
   - Request Body: {"qry_tp": "4"} (당일 누적)
```

---

## 🔟 결론

### 📊 현재 시스템 적합도 평가
| 요소 | 현재 상태 | 평가 |
|------|---------|------|
| HTTP 클라이언트 | 완성 | ✅ 재사용 가능 |
| 명령어 디스패치 체계 | 완성 | ✅ 바로 적용 가능 |
| 세션 관리 | 완성 | ✅ 토큰 확보 용이 |
| 메시지 포맷팅 예제 | 완성 | ✅ 참고 가능 |
| **API 함수** | **미작성** | ⚠️ 신규 작성 필요 |
| **rank 핸들러** | **미작성** | ⚠️ 신규 작성 필요 |

### 📌 핵심 요약
1. ✅ **기반은 탄탄함**: 이미 구현된 HTTP 클라이언트, 세션 관리, 명령어 체계 등이 충분히 완성됨
2. ⚠️ **TR 명세 재확인 필수**: 제시된 지시사항의 일부 TR 참조가 부정확 → `/tr_docs` 직접 검토 필요
3. 🔧 **구현 난이도**: 중하 (기존 패턴 재사용하면 1-2시간 소요)
4. 📈 **예상 코드량**: API 함수 4개 + 핸들러 1개 + dispatch 추가 = ~300 LOC

---

**작성일**: 2025년  
**대상**: 코딩 에이전트  
**상태**: 검증 완료 및 실장 준비 완료 ✅
