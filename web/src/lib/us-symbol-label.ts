import names from "./us-symbol-names.json";

const NAME_MAP = names as Record<string, string>;
const HANGUL = /[가-힣]/;

export function usSymbolKey(raw: string | undefined): string {
  const text = String(raw || "")
    .trim()
    .toUpperCase();
  const noteAt = text.indexOf("(");
  return (noteAt >= 0 ? text.slice(0, noteAt) : text).trim();
}

function hangulName(value: string | undefined): string {
  const name = String(value || "").trim();
  return HANGUL.test(name) ? name : "";
}

export function usSymbolLabel(raw: string | undefined, snapshotName?: string): string {
  const code = String(raw || "").trim();
  if (!code) return "";
  const name = hangulName(snapshotName) || hangulName(NAME_MAP[usSymbolKey(code)]);
  if (name) return `${name} (${code})`;
  return code;
}

export function usSymbolList(codes: string[] | undefined, snapshotNames?: string[]): string {
  const list = (codes || []).filter(Boolean);
  if (list.length === 0) return "-";
  return list.map((code, index) => usSymbolLabel(code, snapshotNames?.[index])).join(", ");
}

export function usSymbolSearchText(codes: string[] | undefined, snapshotNames?: string[]): string[] {
  const list = codes || [];
  const out: string[] = [];
  list.forEach((code, index) => {
    out.push(code);
    const label = usSymbolLabel(code, snapshotNames?.[index]);
    if (label && label !== code) out.push(label);
  });
  return out;
}
