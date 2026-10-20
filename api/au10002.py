from api.au10002 import fn_au10002
from utils.session import clear_token_cache_file

def handle_login(mode: str, config: dict) -> str:
    ...
    # 토큰 캐시 삭제 및 기존 토큰 폐기
    clear_token_cache_file()
    try:
        revoke_result = fn_au10002(config["host"])
        print(f"[DEBUG] 기존 토큰 폐기 결과: {revoke_result}")
    except Exception as e:
        print(f"[DEBUG] 토큰 폐기 실패: {e}")
    ...

