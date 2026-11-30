"""한국투자증권 Open API 엑셀 → kis_docs/ (manifest + API별 마크다운).

프로젝트 루트에서:
  python scripts/kis_docs_convert.py
  python scripts/kis_docs_convert.py --excel "한국투자증권_오픈API_전체문서_20261129_030008.xlsx"
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_XLSX = ROOT / "한국투자증권_오픈API_전체문서_20261129_030008.xlsx"
OUT_DIR = ROOT / "kis_docs"
API_DIR = OUT_DIR / "apis"


def _safe_name(name: str) -> str:
    text = re.sub(r'[\\/*?:"<>|]', "_", name.strip())
    return text or "sheet"


def _cell(row, idx: int) -> str:
    if idx >= len(row):
        return ""
    val = row.iloc[idx] if hasattr(row, "iloc") else row[idx]
    return str(val).strip() if val == val and val is not None else ""


def _meta_map(df: pd.DataFrame) -> dict[str, str]:
    keys = (
        "API 통신방식",
        "메뉴 위치",
        "API 명",
        "API ID",
        "실전 TR_ID",
        "모의 TR_ID",
        "HTTP Method",
        "실전 Domain",
        "모의 Domain",
        "URL 명",
    )
    out: dict[str, str] = {}
    for _, row in df.iterrows():
        k = _cell(row, 0)
        v = _cell(row, 1)
        if k in keys and v:
            out[k] = v
        if k == "개요" and v and "개요_본문" not in out:
            out["개요_본문"] = v
    return out


def _tables(df: pd.DataFrame) -> list[dict]:
    """Request/Response 섹션별 파라미터 표."""
    sections: list[dict] = []
    current: dict | None = None
    for _, row in df.iterrows():
        c0, c1 = _cell(row, 0), _cell(row, 1)
        if c0 and ("Request" in c0 or "Response" in c0) and "Parameter" in c0 or c0 in (
            "Request Header",
            "Request Query Parameter",
            "Request Body",
            "Response Header",
            "Response Body",
        ):
            if current:
                sections.append(current)
            current = {"title": c0, "rows": []}
            if c1:
                current["rows"].append(_row_dict(row))
            continue
        if current and c1 and c1 not in ("Element", "구분"):
            if c0 == "Layout":
                continue
            current["rows"].append(_row_dict(row))
    if current:
        sections.append(current)
    return sections


def _row_dict(row) -> dict:
    return {
        "element": _cell(row, 1),
        "name_ko": _cell(row, 2),
        "type": _cell(row, 3),
        "required": _cell(row, 4),
        "length": _cell(row, 5),
        "description": _cell(row, 6) if len(row) > 6 else "",
    }


def sheet_to_markdown(sheet_name: str, df: pd.DataFrame) -> str:
    meta = _meta_map(df)
    lines = [f"# {meta.get('API 명') or sheet_name}", ""]
    if meta.get("API ID"):
        lines += [f"- **API ID**: `{meta['API ID']}`", ""]
    for key in (
        "API 통신방식",
        "메뉴 위치",
        "HTTP Method",
        "URL 명",
        "실전 TR_ID",
        "모의 TR_ID",
        "실전 Domain",
        "모의 Domain",
    ):
        if meta.get(key):
            lines.append(f"- **{key}**: `{meta[key]}`")
    lines.append("")
    if meta.get("개요_본문"):
        lines += ["## 개요", "", meta["개요_본문"].replace("\r\n", "\n"), ""]
    for block in _tables(df):
        lines += [f"## {block['title']}", ""]
        lines += [
            "| Element | 한글명 | Type | 필수 | Length | 설명 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for r in block["rows"]:
            if not r["element"]:
                continue
            desc = (r["description"] or "").replace("\n", " ").replace("|", "\\|")[:200]
            lines.append(
                f"| {r['element']} | {r['name_ko']} | {r['type']} | {r['required']} | {r['length']} | {desc} |"
            )
        lines.append("")
    lines += [f"> 원본 시트명: `{sheet_name}`", ""]
    return "\n".join(lines)


def build_manifest(xls: pd.ExcelFile) -> list[dict]:
    df = pd.read_excel(xls, sheet_name="API 목록").fillna("")
    rows = []
    for _, row in df.iterrows():
        api_name = str(row.get("API 명", "")).strip()
        if not api_name:
            continue
        rows.append(
            {
                "api_id": str(row.get("API ID", "")).strip(),
                "api_name": api_name,
                "sheet": api_name,
                "method": str(row.get("HTTP Method", "")).strip(),
                "url": str(row.get("URL 명", "")).strip(),
                "tr_real": str(row.get("실전 TR_ID", "")).strip(),
                "tr_paper": str(row.get("모의 TR_ID", "")).strip(),
                "domain_real": str(row.get("실전 Domain", "")).strip(),
                "domain_paper": str(row.get("모의 Domain", "")).strip(),
                "doc_file": f"apis/{_safe_name(api_name)}.md",
            }
        )
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="KIS Open API xlsx → kis_docs/")
    parser.add_argument("--excel", type=Path, default=DEFAULT_XLSX)
    args = parser.parse_args()
    if not args.excel.is_file():
        raise SystemExit(f"엑셀 없음: {args.excel}")

    API_DIR.mkdir(parents=True, exist_ok=True)
    xls = pd.ExcelFile(args.excel)
    manifest = build_manifest(xls)
    (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    skip = {"API 목록"}
    count = 0
    for sheet in xls.sheet_names:
        if sheet in skip:
            continue
        df = pd.read_excel(xls, sheet_name=sheet).fillna("")
        md = sheet_to_markdown(sheet, df)
        (API_DIR / f"{_safe_name(sheet)}.md").write_text(md, encoding="utf-8")
        count += 1

    readme = f"""# 한국투자증권 Open API 명세 (로컬)

- **원본**: `{args.excel.name}` (프로젝트 루트, 수동 갱신)
- **재생성**: `python scripts/kis_docs_convert.py`
- **목록**: `manifest.json` ({len(manifest)}건)
- **상세**: `apis/{{API명}}.md` ({count}건)

구현 시 `kis/` 패키지는 이 명세를 따르며, 키움 `api/`·`tr_docs/` 와 분리합니다.
Phase 1~4 매핑은 `kis_docs/implemented.json` 참고.
"""
    (OUT_DIR / "README.md").write_text(readme, encoding="utf-8")
    print(f"manifest {len(manifest)} · apis {count} → {OUT_DIR}")


if __name__ == "__main__":
    main()