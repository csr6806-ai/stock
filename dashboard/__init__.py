"""Public read-only web dashboard (FastAPI). Isolated from trading/api."""

__all__ = ["app"]


def __getattr__(name: str):
    if name == "app":
        from dashboard.app import app as _app

        return _app
    raise AttributeError(name)
