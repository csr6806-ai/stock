"use client";

import { useMemo, useState } from "react";

export type SectorTile = {
  sector_code?: string;
  gics_major?: string;
  sub_sector?: string;
  us_return_pct?: number | null;
  effective_us_score?: number | null;
  corr_strength?: string;
  kr_codes?: string[];
  us_etfs?: string[];
  fallback_used?: string;
};

const FALLBACK_KO: Record<string, string> = {
  MAP_MISSING: "매핑 없음",
  PROXY_QQQ_SPY: "대표 지수 펀드 대체",
  UNMAPPED: "미매핑",
  DISABLED: "사용 안 함",
  DOMESTIC: "국내 기준",
  TICKER: "개별 종목 시세",
  CACHE_MISS: "저장된 시세 없음",
};

function fallbackLabel(code: string | undefined): string {
  const raw = String(code || "").trim();
  if (!raw) return "";
  return FALLBACK_KO[raw] || "기타 대체";
}

function heatClass(ret: number | null | undefined): string {
  if (ret == null || Number.isNaN(ret)) return "sector-tile sector-flat";
  if (ret >= 1.5) return "sector-tile sector-up-strong";
  if (ret > 0) return "sector-tile sector-up";
  if (ret <= -1.5) return "sector-tile sector-down-strong";
  if (ret < 0) return "sector-tile sector-down";
  return "sector-tile sector-flat";
}

export function UsSectorHeatmap({
  sectors,
  warning,
}: {
  sectors: SectorTile[];
  warning?: string;
}) {
  const [gics, setGics] = useState("");
  const [corr, setCorr] = useState("");
  const [selected, setSelected] = useState<SectorTile | null>(null);
  const majors = useMemo(
    () => Array.from(new Set(sectors.map((row) => String(row.gics_major || "")).filter(Boolean))),
    [sectors],
  );
  const visible = sectors.filter((row) => {
    if (gics && row.gics_major !== gics) return false;
    if (corr && row.corr_strength !== corr) return false;
    return true;
  });

  return (
    <section className="card" id="us-sector-panel">
      <h2>미국 세분화 섹터</h2>
      {warning ? <p className="muted">{warning}</p> : null}
      <div className="sector-filters">
        <label>
          업종 대분류
          <select value={gics} onChange={(e) => setGics(e.target.value)}>
            <option value="">전체</option>
            {majors.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <label>
          연관성
          <select value={corr} onChange={(e) => setCorr(e.target.value)}>
            <option value="">전체</option>
            <option value="상">상</option>
            <option value="중">중</option>
            <option value="하">하</option>
          </select>
        </label>
      </div>
      <div className="sector-grid">
        {visible.map((row) => {
          const ret = row.us_return_pct;
          const label = ret == null || Number.isNaN(Number(ret)) ? "없음" : `${Number(ret) >= 0 ? "+" : ""}${Number(ret).toFixed(2)}%`;
          return (
            <button
              key={row.sector_code}
              type="button"
              className={heatClass(ret == null ? null : Number(ret))}
              onClick={() => setSelected(row)}
            >
              <strong>{row.sub_sector || "이름 없는 섹터"}</strong>
              <span>{label}</span>
              <span className="muted">
                {row.corr_strength || "-"}
                {fallbackLabel(row.fallback_used) ? ` · ${fallbackLabel(row.fallback_used)}` : ""}
              </span>
            </button>
          );
        })}
      </div>
      {visible.length === 0 ? <p className="muted">표시할 섹터가 없습니다.</p> : null}
      {selected ? (
        <div className="sector-detail">
          <h3>
            {selected.sub_sector || "섹터"}
          </h3>
          <p>업종 대분류 {selected.gics_major || "-"} · 연관성 {selected.corr_strength || "-"}</p>
          <p>미국 상장지수펀드 {(selected.us_etfs || []).join(", ") || "-"}</p>
          <p>한국 종목 {(selected.kr_codes || []).join(", ") || "-"}</p>
          {fallbackLabel(selected.fallback_used) ? <p>대체 시세 {fallbackLabel(selected.fallback_used)}</p> : null}
        </div>
      ) : null}
    </section>
  );
}
