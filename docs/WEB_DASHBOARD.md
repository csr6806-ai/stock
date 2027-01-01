# ai-stock 웹 대시보드 (Supabase + Vercel)

apple-shop 과 **같은 인프라 패턴**만 이식했습니다. 결제·쇼핑몰 UI는 포함하지 않습니다.  
운영 정본 UI는 Oracle **`dashboard/` FastAPI** 입니다(`dashboard/version.py` 의 `v…` 표기).  
`main` 머지 후 `scripts/cloud_update.sh`(autodeploy ~30s)가 `dashboard/` 변경 시 **`ai-stock-dashboard` 재기동**까지 수행합니다.  
`web/` Next.js(Vercel)는 보조면이며, 고도화는 FastAPI에 먼저 적용합니다.

## 아키텍처

| 역할 | 구성 |
|------|------|
| DB/Auth | **별도** Supabase 프로젝트 (Postgres + RLS) |
| 웹 | Next.js App Router → **Vercel** |
| 실시간 | SSE 대신 **4초 polling** (`/api/pulse` 후 바뀐 항목만). 탭이 숨겨지면 폴링을 멈춤 |
| 수집·봇 | 기존 Python (`main.py`) → `utils.supabase_sync` 로 upsert |

FastAPI+uvicorn+SSE 는 Vercel 서버리스에 올리지 않습니다.

## 1) Supabase SQL

1. apple-shop 과 **다른** Supabase 프로젝트 생성
2. SQL Editor에서 순서대로 실행:
   - `supabase/schema.sql`
   - `supabase/grants.sql`
   - `supabase/migrations/20261231_lean_storage_and_event_key.sql` (`event_key` 유니크 제약·오래된 행 정리)
   - `supabase/migrations/20261231_control_tower_v2.sql` (`control_commands` 큐·정리 함수)
   - `supabase/migrations/20261231_quant_lab_commands.sql` (퀀트 랩 승인·복구 명령 허용)
3. Project Settings → API 에서 URL / anon / **service_role** 확인

민감 테이블은 anon SELECT 를 막았고, Next API·Python 워커만 `service_role` 로 접근합니다.

## 2) 로컬 env

```bash
cd web
cp .env.example .env.local
# 값 채우기 (아래 “필요한 키” 참고)
npm install
npm run dev
```

점검: `http://localhost:3000/api/setup/status` (시크릿 값은 안 나옴)

## 3) Vercel 배포

```bash
cd web
npx vercel login
npx vercel link          # Root Directory = web
npm run sync:vercel-env  # .env.local → Vercel env
# Vercel 대시보드에서 Redeploy
```

`main` 머지 후 **Vercel Production이 자동 배포**합니다. 웹 UI 변경은 텔레그램 `restart` / Oracle 봇 재기동이 필요 없습니다(봇·매매 프로세스와 별개).  
헤더·로그인에 표시되는 화면 버전은 `web/src/lib/dashboard-version.ts` 의 `DASHBOARD_UI_VERSION`(현재 `v6.25`)이며, 운영 정본은 `utils/app_version.py` 와 맞춥니다. 형식은 `v6.25` 이고, 소스 배포마다 minor 를 올립니다. 휴대폰에서는 화면을 내려도 하단 메뉴가 화면 아래에 붙어 있습니다. 미국 섹터 화면은 미국 종목·상장지수펀드를 `한글명 (코드)` 로 보여 주고, 한글명이 확인되지 않은 코드는 코드만 표시합니다. 미국 등락률이 저장되어 있지 않으면 `등락률 자료 없음`과 중간 점수 `50.0`을 함께 보여 줍니다.

Production URL 을 `NEXT_PUBLIC_SITE_URL` 에 넣고 다시 `sync:vercel-env` → Redeploy.

커스텀 도메인: Vercel → Domains → DNS(CNAME/A) 연결 후 동일하게 `NEXT_PUBLIC_SITE_URL` 갱신.

## 4) Python 워커 적재

Oracle/로컬 봇 환경에:

```bash
export SUPABASE_URL=https://xxxx.supabase.co
export SUPABASE_SERVICE_ROLE_KEY=eyJ...   # service_role 만
python -m utils.supabase_sync status
python -m utils.supabase_sync push
python -m utils.supabase_sync push --force
```

- `push`: overview / positions / analytics / review(1·3·7일) + 최근 이벤트 배치. 외부계좌·트레일링 복기는 웹이 읽지 않아 기본으로 올리지 않고, `push-external` 로만 올린다. 내용이 같으면 스냅샷 전송을 건너뛰고 `"skip: unchanged"` 를 남긴다. 이미 올린 이벤트 키는 다시 보내지 않는다. `--force` 는 이 비교를 건너뛴다.
- `push-events`: 이벤트만 배치 적재. `push-external`: 외부계좌·트레일링 복기만 업서트
- 텔레그램 이벤트 기록 시 `record_dashboard_event` 가 설정돼 있으면 큐에만 넣고 즉시 반환한다. 백그라운드 워커가 배치로 전송한다.

봇이 시작되고 Supabase 가 설정돼 있으면 기본 60초마다 `push` 한다. 해시가 같으면 업로드를 건너뛴다. 별도 cron 도 가능하다.

## 필요한 키 (사용자가 준비)

채팅에 붙여넣지 말고, `web/.env.local` · Vercel env · 봇 서버 env 에만 넣으세요.

| 키 | 어디서 | 용도 |
|----|--------|------|
| `NEXT_PUBLIC_SUPABASE_URL` | Supabase → Settings → API → Project URL | 공개 URL |
| `NEXT_PUBLIC_SUPABASE_ANON_KEY` | API → `anon` / `publishable` | 공개 키 (설정 점검) |
| `SUPABASE_SERVICE_ROLE_KEY` | API → `service_role` | **비밀**. Next 서버·Python 워커만 |
| `NEXT_PUBLIC_SITE_URL` | Vercel 배포 URL 또는 커스텀 도메인 | 사이트 기준 URL |
| `ADMIN_PASSWORD` | 직접 정한 비밀번호 | 대시보드 로그인 |

선택: 봇 서버에 `SUPABASE_URL`(또는 `NEXT_PUBLIC_SUPABASE_URL` 동일 값) + `SUPABASE_SERVICE_ROLE_KEY`.

## API 계약 (기존 FastAPI와 맞춤)

로그인 쿠키 필요 (`/api/admin/login`).

- `GET /api/pulse` — 개요·보유·분석·복기·미국 섹터·신호 태그·퀀트 랩 스냅샷 시각과 최신 이벤트 커서를 동시에 조회한다. 같으면 `304`
- `GET /api/overview` — `If-None-Match` 가 같으면 `304`
- `GET /api/positions` — `If-None-Match` 가 같으면 `304`
- `GET /api/events?category=&q=&limit=` — 기본 50건, 최대 200건. 최신 이벤트가 같으면 `304`
- `GET /api/analytics?days=30` — `If-None-Match` 가 같으면 `304`
- `GET /api/review?days=7` (매수 추격·매도 재주문·유예매도 복기) — `If-None-Match` 가 같으면 `304`
- `GET /api/quant-lab` — 퀀트 랩 요약 스냅샷. `If-None-Match` 가 같으면 `304`
- `GET /api/setup/status` (비로그인 가능, 시크릿 미노출)

## 완료 체크

- [ ] schema + grants 실행
- [ ] `.env.local` + `sync:vercel-env` + Redeploy
- [ ] `/api/setup/status` 에서 configured=true
- [ ] `python -m utils.supabase_sync push` 후 대시보드에 overview/positions/events 표시
- [ ] service_role / ADMIN_PASSWORD 가 git·클라이언트에 없음
