import json
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "config" / "data"
WATCHLIST_FILE = DATA_DIR / "gdcrs_watchlist.json"

_DEFAULT: dict = {"items": []}


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _save_json(path: Path, data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def load_watchlist() -> dict:
    if not WATCHLIST_FILE.exists():
        _save_json(WATCHLIST_FILE, _DEFAULT.copy())
        return _DEFAULT.copy()
    return _load_json(WATCHLIST_FILE)


def save_watchlist(data: dict) -> None:
    _save_json(WATCHLIST_FILE, data)


def list_items() -> list[dict]:
    return load_watchlist()["items"]


def add_item(stk_cd: str, amount: int, stk_nm: str = "") -> None:
    data = load_watchlist()
    data["items"].append(
        {"stk_cd": stk_cd, "stk_nm": stk_nm, "amount": amount}
    )
    save_watchlist(data)


def update_item_names(items: list[dict]) -> None:
    """items에 stk_nm이 반영된 경우 watchlist 파일을 갱신한다."""
    data = load_watchlist()
    data["items"] = items
    save_watchlist(data)


def clear_all_items() -> int:
    data = load_watchlist()
    count = len(data["items"])
    data["items"] = []
    save_watchlist(data)
    return count


def remove_item_by_index(display_no: int) -> bool:
    """display_no: 목록 조회 시 1부터 부여되는 번호"""
    data = load_watchlist()
    items = data["items"]
    index = display_no - 1
    if index < 0 or index >= len(items):
        return False
    del items[index]
    data["items"] = items
    save_watchlist(data)
    return True
