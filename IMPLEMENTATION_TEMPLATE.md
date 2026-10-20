# AI-Stock 프로젝트 - 상위 20개 종목 순위 조회 기능 구현 템플릿

## 🎯 목표
사용자가 `rank` 또는 `rank {번호}`를 입력하면 상위 20개 종목을 조회하는 기능 구현

---

## 📂 파일 구조 및 구현 순서

```
Step 1: API 함수 작성 (4개 파일)
  ├─ api/ka10032.py    (거래대금)
  ├─ api/ka10027.py    (상승률)
  ├─ api/ka10030.py    (거래량)
  └─ api/ka00198.py    (인기검색)

Step 2: 핸들러 작성
  └─ telegram/commands/rank.py (신규)

Step 3: 라우팅 추가
  └─ telegram/commands/dispatch.py (수정)
```

---

## 🔧 Step 1: API 함수 작성

### 📝 api/ka10032.py (거래대금 상위)

```python
"""거래대금상위요청 (ka10032)
참조: /tr_docs/ka10032.md
URL: /api/dostk/rkinfo
메서드: POST
"""

from api.client import post_api


def fn_ka10032(host: str, token: str) -> dict:
    """
    거래대금 상위 20개 종목 조회
    
    Args:
        host: API 호스트 URL (e.g., "https://api.kiwoom.com")
        token: 접근토큰
    
    Returns:
        {
            "result_list": [
                {
                    "stk_cd": "005930",
                    "stk_nm": "삼성전자",
                    "cur_prc": "70700",
                    "flu_rt": "+0.57",
                    "trde_prica": "3000000",  # 거래대금 (백만원 단위)
                    ...
                },
                ...  # 최대 20개
            ],
            "return_code": 0,
            "return_msg": "정상적으로 처리되었습니다"
        }
    """
    body = {
        "crd_tp": "0",        # 신용구분: 0=전체조회
        "stk_tp": "0",        # 종목구분: 0=전체조회
        "trde_qty_tp": "0",   # 거래량구분: 0=전체조회
        "pric_tp": "0",       # 가격구분: 0=전체조회
        "mac_tp": "0",        # 시가총액구분: 0=전체조회
        "stex_tp": "3",       # 거래소구분: 3=통합
    }
    
    result, _ = post_api(
        host,
        "/api/dostk/rkinfo",
        api_id="ka10032",
        token=token,
        body=body
    )
    
    return result
```

---

### 📝 api/ka10027.py (상승률 상위)

```python
"""전일대비등락률상위요청 (ka10027)
참조: /tr_docs/ka10027.md
URL: /api/dostk/rkinfo
"""

from api.client import post_api


def fn_ka10027(host: str, token: str) -> dict:
    """
    상승률 상위 20개 종목 조회
    
    Returns:
        {
            "result_list": [
                {
                    "stk_cd": "000660",
                    "stk_nm": "SK하이닉스",
                    "cur_prc": "142600",
                    "flu_rt": "+5.25",  # 등락률 (%)
                    ...
                },
                ...
            ]
        }
    """
    body = {
        "crd_tp": "0",
        "stk_tp": "0",
        "trde_qty_tp": "0",
        "pric_tp": "0",
        "mac_tp": "0",
        "stex_tp": "3",
    }
    
    result, _ = post_api(
        host,
        "/api/dostk/rkinfo",
        api_id="ka10027",
        token=token,
        body=body
    )
    
    return result
```

---

### 📝 api/ka10030.py (거래량 상위)

```python
"""당일거래량상위요청 (ka10030)
참조: /tr_docs/ka10030.md
"""

from api.client import post_api


def fn_ka10030(host: str, token: str) -> dict:
    """거래량 상위 20개 종목 조회"""
    body = {
        "crd_tp": "0",
        "stk_tp": "0",
        "trde_qty_tp": "0",
        "pric_tp": "0",
        "mac_tp": "0",
        "stex_tp": "3",
    }
    
    result, _ = post_api(
        host,
        "/api/dostk/rkinfo",
        api_id="ka10030",
        token=token,
        body=body
    )
    
    return result
```

---

### 📝 api/ka00198.py (인기검색 순위)

```python
"""실시간종목조회순위 (ka00198)
참조: /tr_docs/ka00198.md
URL: /api/dostk/stkinfo (다른 엔드포인트!)
"""

from api.client import post_api


def fn_ka00198(host: str, token: str, qry_tp: str = "4") -> dict:
    """
    실시간 종목 조회 순위 (인기검색)
    
    Args:
        qry_tp: 조회 기준
            1: 1분
            2: 10분
            3: 1시간
            4: 당일 누적 (기본값)
            5: 30초
    
    Returns:
        {
            "item_inq_rank": [  # ⚠️ result_list가 아님!
                {
                    "stk_cd": "005930",
                    "stk_nm": "삼성전자",
                    "bigd_rank": "1",
                    "base_comp_chgr": "+0.57",  # 기준가 대비 등락율
                    ...
                },
                ...
            ]
        }
    """
    body = {"qry_tp": qry_tp}
    
    result, _ = post_api(
        host,
        "/api/dostk/stkinfo",  # ⚠️ rkinfo가 아님!
        api_id="ka00198",
        token=token,
        body=body
    )
    
    return result
```

---

## 🔧 Step 2: 핸들러 함수 작성

### 📝 telegram/commands/rank.py (신규 파일)

```python
"""상위 종목 순위 조회 명령어 핸들러"""

from utils import session
from api.ka10032 import fn_ka10032
from api.ka10027 import fn_ka10027
from api.ka10030 import fn_ka10030
from api.ka00198 import fn_ka00198


def handle_rank_menu() -> str:
    """rank 메뉴 출력"""
    return """=== 상위 종목 조회 메뉴 ===
1. 거래대금 상위 20위
2. 상승률 상위 20위
3. 거래량 상위 20위
4. 인기검색 상위 20위
사용법: rank {번호} (예: rank 2)"""


def handle_rank(rank_type: str) -> str:
    """
    rank {번호} 처리
    
    Args:
        rank_type: "1" ~ "4"
    
    Returns:
        포맷팅된 상위 20개 종목 리스트 또는 에러 메시지
    """
    # 토큰 확인
    token = session.get_token()
    host_url = session.get_host_url()
    
    if not token or not host_url:
        return "호스트 URL이 설정되어 있지 않습니다. 로그인 후 다시 시도하세요."
    
    try:
        if rank_type == "1":
            return _handle_rank_trading_value(host_url, token)
        elif rank_type == "2":
            return _handle_rank_fluct_rate(host_url, token)
        elif rank_type == "3":
            return _handle_rank_trading_volume(host_url, token)
        elif rank_type == "4":
            return _handle_rank_popular_search(host_url, token)
        else:
            return "사용법: rank {1~4} (예: rank 2)"
    
    except Exception as e:
        return f"조회 중 오류 발생: {str(e)}"


def _handle_rank_trading_value(host: str, token: str) -> str:
    """거래대금 상위 20위"""
    result = fn_ka10032(host, token)
    
    if result.get("return_code") != 0:
        return f"조회 실패: {result.get('return_msg', '알 수 없는 오류')}"
    
    items = result.get("result_list", [])[:20]
    if not items:
        return "데이터가 없습니다."
    
    # 포맷팅
    lines = [
        "🏆 거래대금 상위 20위",
        "",
        "순위 | 종목명(종목코드)    | 현재가  | 등락률   | 거래대금",
        "-" * 70,
    ]
    
    for idx, item in enumerate(items, 1):
        stk_nm = item.get("stk_nm", "")[:12]  # 길이 제한
        stk_cd = item.get("stk_cd", "")
        cur_prc = item.get("cur_prc", "").lstrip("+-") or "0"
        flu_rt = item.get("flu_rt", "0")
        trde_prica = item.get("trde_prica", "0")
        
        line = f"{idx:2d}. | {stk_nm:12s}({stk_cd}) | {cur_prc:>7s} | {flu_rt:>6s}% | {trde_prica:>10s}"
        lines.append(line)
    
    return "\n".join(lines)


def _handle_rank_fluct_rate(host: str, token: str) -> str:
    """상승률 상위 20위"""
    result = fn_ka10027(host, token)
    
    if result.get("return_code") != 0:
        return f"조회 실패: {result.get('return_msg', '알 수 없는 오류')}"
    
    items = result.get("result_list", [])[:20]
    if not items:
        return "데이터가 없습니다."
    
    lines = [
        "📈 상승률 상위 20위",
        "",
        "순위 | 종목명(종목코드)    | 현재가  | 등락률",
        "-" * 60,
    ]
    
    for idx, item in enumerate(items, 1):
        stk_nm = item.get("stk_nm", "")[:12]
        stk_cd = item.get("stk_cd", "")
        cur_prc = item.get("cur_prc", "").lstrip("+-") or "0"
        flu_rt = item.get("flu_rt", "0")
        
        line = f"{idx:2d}. | {stk_nm:12s}({stk_cd}) | {cur_prc:>7s} | {flu_rt:>6s}%"
        lines.append(line)
    
    return "\n".join(lines)


def _handle_rank_trading_volume(host: str, token: str) -> str:
    """거래량 상위 20위"""
    result = fn_ka10030(host, token)
    
    if result.get("return_code") != 0:
        return f"조회 실패: {result.get('return_msg', '알 수 없는 오류')}"
    
    items = result.get("result_list", [])[:20]
    if not items:
        return "데이터가 없습니다."
    
    lines = [
        "📊 거래량 상위 20위",
        "",
        "순위 | 종목명(종목코드)    | 현재가  | 등락률  | 거래량",
        "-" * 65,
    ]
    
    for idx, item in enumerate(items, 1):
        stk_nm = item.get("stk_nm", "")[:12]
        stk_cd = item.get("stk_cd", "")
        cur_prc = item.get("cur_prc", "").lstrip("+-") or "0"
        flu_rt = item.get("flu_rt", "0")
        trde_qty = item.get("trde_qty", "0")
        
        line = f"{idx:2d}. | {stk_nm:12s}({stk_cd}) | {cur_prc:>7s} | {flu_rt:>6s}% | {trde_qty:>10s}"
        lines.append(line)
    
    return "\n".join(lines)


def _handle_rank_popular_search(host: str, token: str) -> str:
    """인기검색 상위 20위"""
    result = fn_ka00198(host, token, qry_tp="4")  # 당일 누적
    
    if result.get("return_code") != 0:
        return f"조회 실패: {result.get('return_msg', '알 수 없는 오류')}"
    
    # ⚠️ item_inq_rank 사용!
    items = result.get("item_inq_rank", [])[:20]
    if not items:
        return "데이터가 없습니다."
    
    lines = [
        "🔥 인기검색 상위 20위",
        "",
        "순위 | 종목명(종목코드)    | 현재가  | 등락률",
        "-" * 60,
    ]
    
    for idx, item in enumerate(items, 1):
        stk_nm = item.get("stk_nm", "")[:12]
        stk_cd = item.get("stk_cd", "")
        past_prc = item.get("past_curr_prc", "").lstrip("+-") or "0"
        chgr = item.get("base_comp_chgr", "0")
        
        line = f"{idx:2d}. | {stk_nm:12s}({stk_cd}) | {past_prc:>7s} | {chgr:>6s}%"
        lines.append(line)
    
    return "\n".join(lines)
```

---

## 🔧 Step 3: dispatch.py 수정

### 📝 telegram/commands/dispatch.py (수정)

기존 코드 상단(import 섹션)에 추가:

```python
from telegram.commands.rank import handle_rank_menu, handle_rank
```

기존 코드의 `dispatch_command()` 함수 내부에 추가 (help 명령 이전 쯤):

```python
def dispatch_command(text: str) -> str | None:
    """명령어를 파싱하고 처리 결과 메시지를 반환한다."""
    command = text.strip()
    lower_command = command.lower()
    
    # ... 기존 코드 ...
    
    # ✅ 추가: rank 명령어
    if lower_command == "rank":
        return handle_rank_menu()
    
    if lower_command.startswith("rank "):
        rank_type = command[5:].strip()
        if not rank_type.isdigit() or rank_type not in ["1", "2", "3", "4"]:
            return "사용법: rank {1~4} (예: rank 2)"
        return handle_rank(rank_type)
    
    # ... 나머지 코드 ...
```

또한 help 메시지에도 추가:

```python
if lower_command == "help":
    help_text = [
        "📚 AI-Stock 사용 가능한 명령어 목록",
        "",
        "🔐 로그인 관련:",
        # ... 기존 항목 ...
        "",
        "📊 상위 종목 조회:",  # ✅ 새로 추가
        "  rank - 상위 종목 메뉴 표시",
        "  rank {1~4} - 상위 20개 조회 (1:거래대금, 2:상승률, 3:거래량, 4:인기검색)",
        "",
        # ... 나머지 항목 ...
    ]
    return "\n".join(help_text)
```

---

## 📋 체크리스트

### 구현 단계별 점검

- [ ] **Step 1: API 함수**
  - [ ] `api/ka10032.py` 생성 및 테스트
  - [ ] `api/ka10027.py` 생성 및 테스트
  - [ ] `api/ka10030.py` 생성 및 테스트
  - [ ] `api/ka00198.py` 생성 (주의: 엔드포인트 `/api/dostk/stkinfo`)
  - [ ] 각 함수 import 가능성 확인

- [ ] **Step 2: 핸들러**
  - [ ] `telegram/commands/rank.py` 생성
  - [ ] `handle_rank_menu()` 테스트
  - [ ] `handle_rank(rank_type)` 각 경우 테스트
  - [ ] 에러 처리 확인 (토큰 없음, API 오류 등)

- [ ] **Step 3: dispatch.py**
  - [ ] import 추가
  - [ ] rank 명령어 라우팅 추가
  - [ ] rank {번호} 라우팅 추가
  - [ ] help 텍스트 업데이트

### 테스트 시나리오

1. **메뉴 표시 테스트**
   ```
   사용자 입력: rank
   예상 출력: === 상위 종목 조회 메뉴 === ... rank 2
   ```

2. **거래대금 조회 테스트**
   ```
   사용자 입력: rank 1
   예상 출력: 🏆 거래대금 상위 20위 [테이블]
   ```

3. **잘못된 입력 테스트**
   ```
   사용자 입력: rank 5
   예상 출력: 사용법: rank {1~4} (예: rank 2)
   ```

4. **토큰 없을 때**
   ```
   사용자 입력: rank 2 (로그인 안 함)
   예상 출력: 호스트 URL이 설정되어 있지 않습니다. 로그인 후 다시 시도하세요.
   ```

---

## ⚠️ 주의사항

### 필드명 차이

| API | 응답 배열명 | 필드명 |
|-----|----------|--------|
| ka10032/ka10027/ka10030 | `result_list` | `stk_cd`, `cur_prc`, `flu_rt` |
| ka00198 | **`item_inq_rank`** ⚠️ | `stk_cd`, `past_curr_prc` ⚠️, `base_comp_chgr` |

### 현재가 필드 정규화

```python
# ka10032, ka10027, ka10030에서
cur_prc = "+70700"  # 부호 포함
cur_prc_clean = cur_prc.lstrip("+-")  # "70700"

# ka00198에서
past_prc = "+70700"
past_prc_clean = past_prc.lstrip("+-")
```

### 메시지 길이 제한

텔레그램 메시지 최대 길이: 4096자  
→ 상위 20개 테이블은 보통 3000자 이하이므로 문제없음

---

## 🚀 구현 순서 권장안

1. **api/ka10032.py** 작성 및 매뉴얼 테스트
   ```bash
   python -c "from api.ka10032 import fn_ka10032; print(fn_ka10032('https://mockapi.kiwoom.com', 'test_token'))"
   ```

2. **나머지 API 함수** 작성 (3개)

3. **telegram/commands/rank.py** 작성

4. **dispatch.py** 수정 및 통합 테스트
   ```
   텔레그램: rank
   텔레그램: rank 1
   텔레그램: rank 2
   ```

---

**예상 구현 시간**: 1~2시간  
**예상 코드량**: ~400 LOC  
**난이도**: ⭐⭐ (중하)
