# 이 파일을 config/config.py 로 복사한 뒤 실제 값을 채우세요.
# config/config.py 는 .gitignore · git_sync 보안 검사 대상이며 GitHub 에 올리지 않습니다.

# 실제투자용 HTTP와 소켓 URL
real_host_url = "https://api.kiwoom.com"
real_socket_url = "wss://api.kiwoom.com:10000"

# 모의투자용 HTTP와 소켓 URL
paper_host_url = "https://mockapi.kiwoom.com"
paper_socket_url = "wss://mockapi.kiwoom.com:10000"

# 실제투자용 앱 키와 시크릿
real_app_key = ""
real_app_secret = ""

# 모의투자용 앱 키와 시크릿
paper_app_key = ""
paper_app_secret = ""

# 텔레그램용 챗 아이디와 토큰
telegram_chat_id = ""
telegram_token = ""

# 계좌번호 — HTS에 보이는 8자리만 (뒤 01·10 등 상품코드 붙이지 않음, login paper/real과 짝)
paper_account_number = ""
real_account_number = ""
# 하위 호환 (모의 계좌와 동일)
account_number = paper_account_number

# Google Gemini (자연어·anss) — 둘 다 채우면 호출마다 무작위 사용
google_ai_api_key = ""
google_ai_api_key_2 = ""

# Google Drive (텔레그램 드라이브적용) — 서비스 계정 JSON 경로 또는 OAuth refresh
# 서비스 계정을 쓰면 Drive dev_prompts 폴더를 그 계정 이메일에 공유해야 한다.
google_drive_service_account_file = ""
google_drive_client_id = ""
google_drive_client_secret = ""
google_drive_refresh_token = ""

# --- 한국투자증권 OpenAPI (키움과 분리 · 실제 값은 KIS Developers / 모의투자 신청 후 기입) ---
kis_real_host_url = "https://openapi.koreainvestment.com:9443"
kis_paper_host_url = "https://openapivts.koreainvestment.com:29443"
kis_real_socket_url = "ws://ops.koreainvestment.com:21000"
kis_paper_socket_url = "ws://ops.koreainvestment.com:31000"
kis_real_app_key = ""
kis_real_app_secret = ""
kis_paper_app_key = ""
kis_paper_app_secret = ""
kis_real_cano = ""
kis_real_acnt_prdt_cd = "01"
kis_paper_cano = ""
kis_paper_acnt_prdt_cd = "01"
kis_hts_id = ""

# --- Public web dashboard (optional; prefer /etc/ai-stock-dashboard.env on Oracle) ---
# Generate: python -c "from dashboard.auth import hash_password; print(hash_password('YOUR_PASSWORD'))"
dashboard_username = ""
dashboard_password_hash = ""  # pbkdf2_sha256$...
dashboard_secret_key = ""     # openssl rand -hex 32
