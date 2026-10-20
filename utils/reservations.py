import json
from pathlib import Path

RESERVATIONS_DIR = Path(__file__).resolve().parent.parent / "config" / "data"
RESERVATIONS_FILE = RESERVATIONS_DIR / "reservations.json"

_DEFAULT: dict = {"next_id": 1, "items": []}


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _save_json(path: Path, data: dict) -> None:
    RESERVATIONS_DIR.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def load_reservations() -> dict:
    if not RESERVATIONS_FILE.exists():
        _save_json(RESERVATIONS_FILE, _DEFAULT.copy())
        return _DEFAULT.copy()
    return _load_json(RESERVATIONS_FILE)


def save_reservations(data: dict) -> None:
    _save_json(RESERVATIONS_FILE, data)


def add_reservation(time_str: str, command: str, *, once: bool = False) -> tuple[int, str, str]:
    data = load_reservations()
    reservation_id = data["next_id"]
    data["next_id"] = reservation_id + 1
    data["items"].append(
        {
            "id": reservation_id,
            "time": time_str,
            "command": command,
            "once": once,
        }
    )
    save_reservations(data)
    return reservation_id, time_str, command


def list_reservations() -> list[dict]:
    return load_reservations()["items"]


def remove_reservation(reservation_id: int) -> bool:
    data = load_reservations()
    items = data["items"]
    new_items = [item for item in items if item["id"] != reservation_id]
    if len(new_items) == len(items):
        return False
    data["items"] = new_items
    save_reservations(data)
    return True


def remove_all_reservations() -> int:
    data = load_reservations()
    count = len(data["items"])
    data["items"] = []
    save_reservations(data)
    return count
