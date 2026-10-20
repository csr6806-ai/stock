# 🚀 START HERE: AI-Stock 상위 20개 종목 순위 조회 기능

> **당신은 지금 어디에 있나요? 아래에서 당신의 역할을 선택하세요.**

---

## 👤 역할별 가이드

### 👨‍💼 **프로젝트 관리자 / 요청자**
> *"이 요청이 정말 구현 가능한가요? 원래 지시사항이 맞나요?"*

**읽을 문서**: 
1. ✅ **ORIGINAL_VS_CORRECTED.md** (10분)
   - 원래 지시사항과 수정사항 비교
   - 왜 ka00190, ka00196이 아닌지 설명
   
2. ✅ **README_FOR_AGENT.md** (5분)
   - 전체 개요 및 예상 시간

**결론**: ✅ 모든 지시사항이 검증되었고, 수정된 내용이 제공되었습니다.

---

### 🛠️ **코딩 에이전트 (AI 또는 신입 개발자)**
> *"어떻게 구현하나요?"*

**읽을 문서** (순서 중요!):

1. ✅ **README_FOR_AGENT.md** (10분)
   - 전체 흐름도
   - 핵심 API 4개 정리
   - 주의사항 3개

2. ✅ **SUMMARY_FOR_CODING_AGENT.md** (15분)
   - 미션 요약
   - Step-by-Step 구현 단계
   - 실제 코드 예제
   - 테스트 시나리오

3. ✅ **IMPLEMENTATION_TEMPLATE.md** (30분)
   - 완전한 코드 템플릿
   - 복사-붙여넣기 가능
   - 각 파일별 구조

4. (선택) **IMPLEMENTATION_ANALYSIS.md**
   - 심화 내용 (필요할 때만)

**시작하기**: SUMMARY_FOR_CODING_AGENT.md부터 지금 읽기!

---

### ⭐ **숙련된 개발자**
> *"빨리 구현하고 싶어요."*

**읽을 문서** (5분 훑기):

1. 📄 **SUMMARY_FOR_CODING_AGENT.md** (스캔)
   - 핵심 API 확인: ka10032, ka10027, ka10030, ka00198
   - 3가지 주의사항만 기억

2. 📄 **IMPLEMENTATION_TEMPLATE.md** (코드만 참고)
   - api/ 4개 함수 코드 복사
   - rank.py 코드 복사
   - dispatch.py 추가 코드 복사

3. 💻 **바로 구현 시작**

**예상 시간**: 1.5시간

---

### 🔬 **아키텍처 리뷰어**
> *"이 디자인이 맞나요?"*

**읽을 문서**:

1. ✅ **IMPLEMENTATION_ANALYSIS.md** (30분)
   - 프로젝트 구조 분석
   - TR 명세 검증
   - 시스템 강점 분석
   - 구현상 주의사항

2. ✅ **ORIGINAL_VS_CORRECTED.md** (15분)
   - 원래 지시사항 평가
   - 개선사항 분석

3. 📄 **README_FOR_AGENT.md**
   - 전체 흐름도 확인

**결론**: 아키텍처가 건전하고, 기존 인프라를 잘 활용하고 있습니다. ✅

---

## 📚 5개 문서 한눈에 보기

| 문서 | 대상 | 시간 | 포함 내용 |
|------|------|------|---------|
| **00_START_HERE.md** | 모두 | 2분 | 본 문서 (가이드) |
| **README_FOR_AGENT.md** | 모두 | 10분 | 개요, 흐름도, 팁 |
| **SUMMARY_FOR_CODING_AGENT.md** | 개발자 | 15분 | 미션, API, Step-by-step |
| **IMPLEMENTATION_TEMPLATE.md** | 개발자 | 30분 | 완전한 코드 예제 |
| **IMPLEMENTATION_ANALYSIS.md** | 리뷰어 | 30분 | 심층 분석, 검증 |
| **ORIGINAL_VS_CORRECTED.md** | 관리자/리뷰어 | 15분 | 지시사항 비교 |

---

## 🎯 당신이 해야 할 일 (5가지)

### 1️⃣ 지금 해야 할 일 (2분)
- [ ] 위의 "역할별 가이드"에서 당신의 역할 선택
- [ ] 해당 문서 첫 번째 것 열기

### 2️⃣ 그 다음 (읽기, 10-30분)
- [ ] 추천 문서 읽기
- [ ] 핵심 개념 이해하기 (API, 명령어, 구조)

### 3️⃣ 그 다음 (구현, 1-2시간)
- [ ] IMPLEMENTATION_TEMPLATE.md의 코드 참고
- [ ] 4개 파일 작성 (api/ka*.py)
- [ ] 1개 파일 작성 (rank.py)
- [ ] 1개 파일 수정 (dispatch.py)

### 4️⃣ 그 다음 (테스트, 30분)
- [ ] 텔레그램에서 `rank` 입력
- [ ] `rank 1`, `rank 2`, `rank 3`, `rank 4` 각각 테스트
- [ ] 에러 케이스 테스트

### 5️⃣ 완료! 🎉
- [ ] 코드 정리 및 주석 추가
- [ ] 팀에 보고

---

## 📖 문서 간 관계도

```
00_START_HERE.md (당신은 여기!)
    │
    ├─→ README_FOR_AGENT.md
    │        │
    │        ├─→ SUMMARY_FOR_CODING_AGENT.md
    │        │        │
    │        │        └─→ IMPLEMENTATION_TEMPLATE.md (코드 작성)
    │        │
    │        └─→ IMPLEMENTATION_ANALYSIS.md (심화)
    │
    └─→ ORIGINAL_VS_CORRECTED.md (지시사항 비교)
```

---

## 🎁 핵심 정보 요약 (1분)

### ✅ 무엇을 구현하나?
텔레그램 봇에서 `rank` 명령어로 상위 20개 종목 조회

### ✅ 사용할 API는?
| 번호 | API | 용도 |
|------|-----|------|
| 1 | ka10032 | 거래대금 상위 |
| 2 | ka10027 | 상승률 상위 |
| 3 | ka10030 | 거래량 상위 |
| 4 | ka00198 | 인기검색 |

### ✅ 얼마나 걸리나?
- **개발**: 1-2시간
- **테스트**: 30분
- **총합**: 2-2.5시간

### ✅ 어렵나?
**난이도**: ⭐⭐ (중하)
**성공률**: 95% (주의사항만 지키면 100%)

### ✅ 기존 코드는?
- ✅ HTTP 클라이언트 완성 (api/client.py)
- ✅ 명령어 라우팅 완성 (dispatch.py)
- ✅ 토큰 관리 완성 (utils/session.py)
- ❌ API 함수는 신규 작성 필요 (4개)
- ❌ 핸들러는 신규 작성 필요 (1개)

---

## 🚨 꼭 기억할 3가지

### ⚠️ 1번: ka00198이 특이해요!
```python
# 다른 API: result_list
items = result.get("result_list", [])

# ka00198만: item_inq_rank
items = result.get("item_inq_rank", [])  # ← 다름!
```

### ⚠️ 2번: 현재가 정규화 필요
```python
# "+70700" → "70700"
cur_prc = cur_prc.lstrip("+-")
```

### ⚠️ 3번: 토큰 확인 필수
```python
if not token or not host_url:
    return "로그인이 필요합니다."
```

---

## 💻 지금 바로 시작하기

### 옵션 A: 빨리 구현하고 싶다면
```
1. README_FOR_AGENT.md 훑기 (5분)
2. IMPLEMENTATION_TEMPLATE.md 열기
3. 코드 복사-붙여넣기 시작
```

### 옵션 B: 제대로 이해하고 구현하고 싶다면
```
1. SUMMARY_FOR_CODING_AGENT.md 읽기 (15분)
2. 핵심 개념 이해하기
3. IMPLEMENTATION_TEMPLATE.md 참고하며 구현
```

### 옵션 C: 완벽하게 검증하고 싶다면
```
1. README_FOR_AGENT.md (10분)
2. SUMMARY_FOR_CODING_AGENT.md (15분)
3. IMPLEMENTATION_ANALYSIS.md (30분)
4. 완벽하게 이해 후 구현
```

---

## ❓ FAQ

### Q: 지금 뭐부터 읽어야 하나요?
**A**: 위의 "역할별 가이드"에서 당신의 역할을 찾아 첫 번째 문서를 여세요.

### Q: 총 읽는 시간이 얼마나 되나요?
**A**: 
- 빨리 (Option A): 15분
- 보통 (Option B): 30분  
- 철저 (Option C): 60분

### Q: 코드를 복사-붙여넣기해도 되나요?
**A**: 네! IMPLEMENTATION_TEMPLATE.md의 코드는 정확하고, 복사-붙여넣기를 권장합니다.

### Q: 원래 지시사항이 틀린 건가요?
**A**: 90% 맞지만, API 선택에서 개선이 필요합니다. ORIGINAL_VS_CORRECTED.md에서 자세히 설명합니다.

### Q: 이미 코드를 작성 중인데, 뭘 확인해야 하나요?
**A**: SUMMARY_FOR_CODING_AGENT.md의 "3가지 주의사항"을 꼭 확인하세요.

---

## 📞 문제가 생기면?

### 에러: "item_inq_rank가 없다"
→ ka00198을 사용했나요? IMPLEMENTATION_TEMPLATE.md의 ka00198 섹션 확인

### 에러: "토큰이 None이다"
→ 로그인했나요? 토큰 확인 코드 추가: 
```python
if not session.get_token():
    return "로그인 후 다시 시도하세요."
```

### 에러: "dispatch.py에서 rank 명령이 먹히지 않는다"
→ import 추가했나요? 
```python
from telegram.commands.rank import handle_rank_menu, handle_rank
```

### 에러: "API 응답이 이상하다"
→ `/tr_docs/ka10032.md` 등의 명세 확인. IMPLEMENTATION_ANALYSIS.md 참고

---

## 🏆 성공의 신호

**당신이 성공했을 때의 텔레그램 대화**:
```
사용자: rank
봇: === 상위 종목 조회 메뉴 === ... rank 2

사용자: rank 2  
봇: 📈 상승률 상위 20위
    1. 삼성전자... +5.25%
    2. SK하이닉스... +3.18%
    ...
```

---

## 🎓 배운 후에

이 프로젝트를 완료하면 배울 수 있는 것:
- ✅ REST API 활용
- ✅ 텔레그램 봇 개발
- ✅ 데이터 포맷팅
- ✅ 예외 처리
- ✅ 코드 재사용

---

## 📝 결론

**당신이 해야 할 일**:
1. ✅ 위의 "역할별 가이드"에서 당신의 역할 선택
2. ✅ 추천 문서 첫 번째 것 지금 열기
3. ✅ 읽으면서 필요한 부분 북마크
4. ✅ 구현 시작

**예상 결과**: 2시간 내에 완성 ✅

---

**다음 단계**: 위의 "역할별 가이드"를 보고 해당 문서를 열어보세요! 🚀

**당신의 역할이 뭔가요?** 👇

- 👨‍💼 [프로젝트 관리자] → ORIGINAL_VS_CORRECTED.md로 이동
- 🛠️ [개발자/에이전트] → README_FOR_AGENT.md로 이동  
- ⭐ [숙련 개발자] → SUMMARY_FOR_CODING_AGENT.md로 이동
- 🔬 [아키텍처 리뷰어] → IMPLEMENTATION_ANALYSIS.md로 이동
