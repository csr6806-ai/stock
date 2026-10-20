# 코딩 에이전트용 최종 요약 및 지시사항

## 📌 미션 요약

**요청**: 텔레그램 봇에서 `rank` 또는 `rank {번호}` 명령어로 상위 20개 종목 조회 기능 추가

**요구사항**:
1. `rank` → 메뉴 출력
2. `rank 1` → 거래대금 상위 20위
3. `rank 2` → 상승률 상위 20위
4. `rank 3` → 거래량 상위 20위
5. `rank 4` → 인기검색 상위 20위

---

## ✅ 프로젝트 준비 상태 평가

### 현재 시스템에서 **이미 완성된 부분** ✅

| 요소 | 위치 | 활용 방법 |
|------|------|---------|
| REST API 클라이언트 | `api/client.py` | `post_api()` 직접 호출 |
| 명령어 디스패치 | `telegram/commands/dispatch.py` | 라우팅만 추가하면 됨 |
| 세션 관리 (토큰) | `utils/session.py` | `session.get_token()`, `session.get_host_url()` |
| 메시지 전송 | `telegram/tel_send.py` | 자동으로 처리됨 |
| 포맷팅 예제 | `dispatch.py` (srch, report 명령) | 패턴 참고 |

### 필요한 **신규 구현** 부분

| 항목 | 개수 | 파일 | 예상 LOC |
|------|-----|------|---------|
| API 함수 | 4개 | `api/ka10032.py`, `ka10027.py`, `ka10030.py`, `ka00198.py` | ~50 |
| 핸들러 함수 | 1개 | `telegram/commands/rank.py` | ~300 |
| dispatch 수정 | 1개 | `telegram/commands/dispatch.py` | ~15 |
| **합계** | | | **~365 LOC** |

---

## 🎯 사용할 API 명시 (최종 결정)

### ⚠️ 주의: 원래 지시사항의 TR 명시 부정확
사용자 지시사항에서는 `ka00190`과 `ka00196`을 권장했으나, 실제 최적 API는 다음과 같습니다.

| 기능 | API ID | API 명 | TR 문서 |
|------|--------|--------|---------|
| 거래대금 상위 | **ka10032** | 거래대금상위요청 | `/tr_docs/ka10032.md` |
| 상승률 상위 | **ka10027** | 전일대비등락률상위요청 | `/tr_docs/ka10027.md` |
| 거래량 상위 | **ka10030** | 당일거래량상위요청 | `/tr_docs/ka10030.md` |
| 인기검색 | **ka00198** | 실시간종목조회순위 | `/tr_docs/ka00198.md` |

### API 명세 참조 방법

1. 각 파일을 `/tr_docs/` 디렉터리에서 확인
2. **Request Body** 필수 필드 확인
3. **Response** 필드명 확인 (⚠️ ka00198은 `item_inq_rank` 사용)

---

## 🔧 구현 단계 (Step-by-Step)

### Phase 1: API 함수 작성 (4개)

#### 1.1 api/ka10032.py 작성
```python
from api.client import post_api

def fn_ka10032(host: str, token: str) -> dict:
    body = {
        "crd_tp": "0", "stk_tp": "0", "trde_qty_tp": "0",
        "pric_tp": "0", "mac_tp": "0", "stex_tp": "3"
    }
    result, _ = post_api(host, "/api/dostk/rkinfo", api_id="ka10032", token=token, body=body)
    return result
```

**참조**: `/tr_docs/ka10032.md` - Body의 `crd_tp`, `stk_tp` 등의 값 확인

#### 1.2 api/ka10027.py, api/ka10030.py 작성
동일한 구조 (body 파라미터만 다름)

#### 1.3 api/ka00198.py 작성 (주의!)
```python
# ⚠️ 엔드포인트가 다름: /api/dostk/rkinfo가 아니라 /api/dostk/stkinfo
# ⚠️ 응답 배열명: result_list가 아니라 item_inq_rank
def fn_ka00198(host: str, token: str, qry_tp: str = "4") -> dict:
    body = {"qry_tp": qry_tp}  # "4" = 당일 누적
    result, _ = post_api(host, "/api/dostk/stkinfo", api_id="ka00198", token=token, body=body)
    return result
```

**참조**: `/tr_docs/ka00198.md`

---

### Phase 2: 핸들러 함수 작성

#### 2.1 telegram/commands/rank.py 신규 생성

**핵심 함수 3개**:

1. `handle_rank_menu()` - 메뉴 출력
   ```
   === 상위 종목 조회 메뉴 ===
   1. 거래대금 상위 20위
   ...
   ```

2. `handle_rank(rank_type)` - 라우터 (1~4 분기)

3. `_handle_rank_*()` 헬퍼 4개 - 각 기능별 구현

**핵심 로직**:
```python
# API 호출
result = fn_ka10032(host, token)

# 에러 체크
if result.get("return_code") != 0:
    return f"실패: {result.get('return_msg')}"

# 데이터 추출 (⚠️ ka00198은 item_inq_rank!)
items = result.get("result_list", [])[:20]

# 포맷팅 (테이블 형식)
for idx, item in enumerate(items, 1):
    # 각 줄 구성
```

---

### Phase 3: dispatch.py 수정

#### 3.1 import 추가
```python
from telegram.commands.rank import handle_rank_menu, handle_rank
```

#### 3.2 dispatch_command() 함수에 추가
```python
if lower_command == "rank":
    return handle_rank_menu()

if lower_command.startswith("rank "):
    rank_type = command[5:].strip()
    if not rank_type.isdigit() or rank_type not in ["1", "2", "3", "4"]:
        return "사용법: rank {1~4} (예: rank 2)"
    return handle_rank(rank_type)
```

#### 3.3 help 메시지 업데이트 (선택)
```python
"  rank - 상위 종목 메뉴 표시",
"  rank {1~4} - 상위 20개 조회",
```

---

## ⚠️ 핵심 주의사항

### 1️⃣ API 엔드포인트 주의
```
ka10032, ka10027, ka10030 → /api/dostk/rkinfo
ka00198                    → /api/dostk/stkinfo ⚠️ 다름!
```

### 2️⃣ 응답 배열명 주의
```python
# ka10032, ka10027, ka10030
result_list = result.get("result_list", [])

# ka00198
item_inq_rank = result.get("item_inq_rank", [])  # ⚠️ 다름!
```

### 3️⃣ 현재가 정규화
```python
# 부호가 포함된 형식: "+70700" → "70700"
cur_prc_clean = cur_prc.lstrip("+-")
```

### 4️⃣ 토큰 확인 (필수!)
```python
from utils import session
token = session.get_token()
host_url = session.get_host_url()

if not token or not host_url:
    return "호스트 URL이 설정되어 있지 않습니다. 로그인 후 다시 시도하세요."
```

### 5️⃣ 상위 20개 제한
```python
items = result.get("result_list", [])[:20]  # 슬라이싱으로 20개 제한
```

---

## 🧪 테스트 시나리오

### 테스트 환경
- 모의투자 로그인 완료 상태
- 토큰이 유효한 상태

### 테스트 케이스

| # | 입력 | 예상 결과 | 체크 |
|---|------|---------|------|
| 1 | `rank` | 메뉴 출력 (4개 옵션) | ✓ |
| 2 | `rank 1` | 거래대금 상위 20위 테이블 | ✓ |
| 3 | `rank 2` | 상승률 상위 20위 테이블 | ✓ |
| 4 | `rank 3` | 거래량 상위 20위 테이블 | ✓ |
| 5 | `rank 4` | 인기검색 상위 20위 테이블 | ✓ |
| 6 | `rank 5` | "사용법: rank {1~4}" 오류 메시지 | ✓ |
| 7 | `rank abc` | "사용법: rank {1~4}" 오류 메시지 | ✓ |
| 8 | `rank 1` (로그인 안 함) | "호스트 URL이 설정되어..." 메시지 | ✓ |

---

## 📚 문서 참조 순서

1. **본 문서** (SUMMARY_FOR_CODING_AGENT.md) - 빠른 이해
2. **IMPLEMENTATION_TEMPLATE.md** - 코드 템플릿 및 상세 구현
3. **IMPLEMENTATION_ANALYSIS.md** - 심화 이해 및 검증

각 파일:
- `/tr_docs/ka10032.md`
- `/tr_docs/ka10027.md`
- `/tr_docs/ka10030.md`
- `/tr_docs/ka00198.md`

---

## 📊 예상 결과물

### 텔레그램 대화 예시

```
사용자: rank

봇: === 상위 종목 조회 메뉴 ===
1. 거래대금 상위 20위
2. 상승률 상위 20위
3. 거래량 상위 20위
4. 인기검색 상위 20위
사용법: rank {번호} (예: rank 2)

사용자: rank 2

봇: 📈 상승률 상위 20위

순위 | 종목명(종목코드)    | 현재가  | 등락률
----|-----|-------|-------|-------
 1. | 삼성전자(005930)    |  70700 | +5.25%
 2. | SK하이닉스(000660) | 142600 | +3.18%
 3. | 현대차(005380)     |  82500 | +2.50%
 ...
20. | 카카오(035720)     |  94500 | +0.50%
```

---

## 🚀 구현 체크리스트

### 개발 단계
- [ ] API 함수 4개 생성
  - [ ] api/ka10032.py
  - [ ] api/ka10027.py
  - [ ] api/ka10030.py
  - [ ] api/ka00198.py (엔드포인트 및 배열명 주의!)

- [ ] telegram/commands/rank.py 생성
  - [ ] handle_rank_menu()
  - [ ] handle_rank()
  - [ ] _handle_rank_*() 4개 헬퍼
  - [ ] 에러 처리 및 토큰 확인

- [ ] dispatch.py 수정
  - [ ] import 추가
  - [ ] rank 명령어 라우팅
  - [ ] rank {1~4} 명령어 라우팅

### 테스트 단계
- [ ] 각 API 함수 개별 테스트
- [ ] rank 메뉴 출력 확인
- [ ] rank 1~4 각각 실행 확인
- [ ] 에러 케이스 테스트 (로그인 안 함, 잘못된 번호)

### 최종 검수
- [ ] 코드 스타일 (PEP 8)
- [ ] 예외 처리 완벽성
- [ ] 텔레그램 메시지 길이 확인 (4096자 이하)
- [ ] 주석 및 docstring 추가

---

## 💡 핵심 팁

1. **먼저 API 함수부터 독립적으로 테스트하세요.**
   ```python
   # 빠른 테스트
   from api.ka10032 import fn_ka10032
   result = fn_ka10032(host_url, token)
   print(result)
   ```

2. **각 API의 응답 구조를 이해한 후 핸들러를 작성하세요.**
   - `result_list` vs `item_inq_rank`
   - 필드명 정확성

3. **포맷팅은 기존 코드(dispatch.py의 srch, report 명령)를 참고하세요.**

4. **테이블 형식보다는 간단한 리스트 형식도 괜찮습니다.**
   ```
   1. 삼성전자(005930) - 70700원, +5.25%
   2. SK하이닉스(000660) - 142600원, +3.18%
   ...
   ```

5. **에러 처리를 철저히 하세요.**
   - 토큰 없음
   - API 호출 실패
   - 빈 응답

---

## ⏱️ 예상 소요 시간

- **API 함수 작성**: 30분
- **핸들러 작성**: 45분
- **dispatch 수정 및 통합**: 15분
- **테스트**: 30분
- **총합**: **2시간**

---

## 🎓 학습 포인트

이 구현을 통해 학습할 수 있는 내용:
1. REST API 클라이언트 활용
2. 텔레그램 봇 명령어 라우팅
3. JSON 응답 파싱
4. 예외 처리 및 유효성 검사
5. 표형식 데이터 포맷팅

---

**문서 작성일**: 2025년  
**대상**: AI 코딩 에이전트  
**상태**: 구현 준비 완료 ✅

**Next Step**: IMPLEMENTATION_TEMPLATE.md를 참고하여 구현 시작!
