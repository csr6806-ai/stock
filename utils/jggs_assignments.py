from pathlib import Path

from utils.file_io import load_json, save_json

DATA_DIR = Path(__file__).resolve().parent.parent / "config" / "data"
ASSIGNMENTS_FILE = DATA_DIR / "jggs_assignments.json"

_DEFAULT: dict = {"items": []}


def load_assignments() -> dict:
    if not ASSIGNMENTS_FILE.exists():
        save_json(ASSIGNMENTS_FILE, _DEFAULT)
    return load_json(ASSIGNMENTS_FILE, _DEFAULT)


def save_assignments(data: dict) -> None:
    save_json(ASSIGNMENTS_FILE, data)


def list_items() -> list[dict]:
    return load_assignments()["items"]


def add_item(cond_seq: str, command: str, cond_name: str = "") -> None:
    data = load_assignments()
    data["items"].append(
        {
            "cond_seq": str(cond_seq),
            "cond_name": cond_name,
            "command": command,
        }
    )
    save_assignments(data)


def update_item_names(items: list[dict]) -> None:
    data = load_assignments()
    data["items"] = items
    save_assignments(data)


def clear_all_items() -> int:
    data = load_assignments()
    count = len(data["items"])
    data["items"] = []
    save_assignments(data)
    return count


def remove_item_by_index(display_no: int) -> bool:
    data = load_assignments()
    items = data["items"]
    index = display_no - 1
    if index < 0 or index >= len(items):
        return False
    del items[index]
    data["items"] = items
    save_assignments(data)
    return True
