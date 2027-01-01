"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { usSymbolList, usSymbolSearchText } from "@/lib/us-symbol-label";

export type KrPair = {
  name?: string;
  code?: string;
};

export type SectorTile = {
  sector_code?: string;
  gics_major?: string;
  sub_sector?: string;
  us_return_pct?: number | null;
  effective_us_score?: number | null;
  corr_strength?: string;
  kr_codes?: string[];
  us_etfs?: string[];
  us_tickers?: string[];
  us_etf_names?: string[];
  us_names?: string[];
  kr_names?: string[];
  kr_pairs?: KrPair[];
  kr_etfs?: string[];
  enabled?: boolean;
  memo?: string;
  fallback_used?: string;
};

export type SectorSummary = {
  total_sectors?: number;
  enabled_sectors?: number;
  high_corr_sectors?: number;
  gics_count?: number;
  morning_us_weight?: number | null;
  nextday_us_weight?: number | null;
  gics_breakdown?: Array<{
    gics_major?: string;
    count?: number;
    high_corr_count?: number;
    enabled_count?: number;
  }>;
};

export type SectorWeightRow = {
  section?: string;
  label?: string;
  setting_key?: string;
  excel_value?: number | null;
  runtime_value?: number | null;
  meets_half?: boolean | null;
  values?: Record<string, string>;
};

export type SectorGuideRow = {
  step?: string;
  category?: string;
  detail?: string;
  note?: string;
};

export type SectorWorkbook = {
  summary?: SectorSummary | null;
  config_weights?: SectorWeightRow[] | null;
  how_to_use?: SectorGuideRow[] | null;
  source_file?: string;
  mapping_loaded?: boolean;
  updated_at?: string;
};

type SubView = "heatmap" | "mapping" | "summary" | "guide";
type MapSort = "default" | "ret-desc" | "ret-asc" | "score-desc";
type EnabledFilter = "" | "Y" | "N";

const FALLBACK_KO: Record<string, string> = {
  MAP_MISSING: "매핑 없음",
  PROXY_QQQ_SPY: "대표 지수 펀드 대체",
  UNMAPPED: "미매핑",
  DISABLED: "사용 안 함",
  DOMESTIC: "국내 기준",
  TICKER: "개별 종목 시세",
  CACHE_MISS: "미국 시세 자료 없음",
};

const SUBVIEWS: Array<{ id: SubView; label: string }> = [
  { id: "heatmap", label: "히트맵" },
  { id: "mapping", label: "매핑 표" },
  { id: "summary", label: "요약·가중치" },
  { id: "guide", label: "사용 가이드" },
];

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

function finiteNumber(value: number | null | undefined): number | null {
  if (value == null) return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function formatPct(value: number | null | undefined): string {
  const number = finiteNumber(value ?? null);
  if (number == null) return "자료 없음";
  return `${number >= 0 ? "+" : ""}${number.toFixed(2)}%`;
}

function formatScore(value: number | null | undefined): string {
  const number = finiteNumber(value ?? null);
  if (number == null) return "-";
  return number.toFixed(1);
}

function returnMissing(value: number | null | undefined): boolean {
  return finiteNumber(value ?? null) == null;
}

function formatScoreCell(row: SectorTile): string {
  const score = formatScore(row.effective_us_score);
  if (returnMissing(row.us_return_pct) && score !== "-") return `${score} (중간값)`;
  return score;
}

function formatReturnScoreLine(row: SectorTile): string {
  if (returnMissing(row.us_return_pct)) {
    const score = formatScore(row.effective_us_score);
    if (score === "-") return "미국 등락률 자료 없음";
    return `미국 등락률 자료 없음 · 중간 점수 ${score}`;
  }
  return `미국 등락률 ${formatPct(row.us_return_pct)} · 점수 ${formatScore(row.effective_us_score)}`;
}

function formatWeight(value: number | null | undefined): string {
  const number = finiteNumber(value ?? null);
  if (number == null) return "-";
  return `${Math.round(number * 1000) / 10}%`;
}

function joinList(values: string[] | undefined): string {
  return (values || []).filter(Boolean).join(", ") || "-";
}

function krPairs(row: SectorTile): KrPair[] {
  if (Array.isArray(row.kr_pairs) && row.kr_pairs.length > 0) {
    return row.kr_pairs;
  }
  const names = row.kr_names || [];
  const codes = row.kr_codes || [];
  const size = Math.max(names.length, codes.length);
  const pairs: KrPair[] = [];
  for (let i = 0; i < size; i += 1) {
    pairs.push({ name: names[i] || "", code: codes[i] || "" });
  }
  return pairs;
}

function usTickerLabel(row: SectorTile): string {
  return usSymbolList(row.us_tickers, row.us_names);
}

function usEtfLabel(row: SectorTile): string {
  return usSymbolList(row.us_etfs, row.us_etf_names);
}

function krPairLabel(row: SectorTile): string {
  const pairs = krPairs(row);
  if (pairs.length === 0) return "-";
  return pairs
    .map((pair) => {
      const name = String(pair.name || "").trim();
      const code = String(pair.code || "").trim();
      if (name && code) return `${name} (${code})`;
      return name || code;
    })
    .filter(Boolean)
    .join(", ");
}

function enabledLabel(enabled: boolean | undefined): string {
  if (enabled == null) return "-";
  return enabled ? "사용" : "사용 안 함";
}

function corrBadgeClass(corr: string | undefined): string {
  if (corr === "상") return "sector-badge sector-badge-high";
  if (corr === "중") return "sector-badge sector-badge-mid";
  if (corr === "하") return "sector-badge sector-badge-low";
  return "sector-badge";
}

function searchBlob(row: SectorTile): string {
  return [
    row.sub_sector,
    row.sector_code,
    row.gics_major,
    ...usSymbolSearchText(row.us_etfs, row.us_etf_names),
    ...usSymbolSearchText(row.us_tickers, row.us_names),
    ...(row.kr_names || []),
    ...(row.kr_codes || []),
    ...(row.kr_etfs || []),
    row.memo,
    ...krPairs(row).flatMap((pair) => [pair.name, pair.code]),
  ]
    .map((value) => String(value || "").toLowerCase())
    .join(" ");
}

function formatSyncTime(value: string | undefined): string {
  const raw = String(value || "").trim();
  if (!raw) return "";
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) return raw.replace("T", " ");
  return date.toLocaleString("ko-KR", { timeZone: "Asia/Seoul", hour12: false });
}

function csvCell(value: string): string {
  if (/[",\n]/.test(value)) return `"${value.replace(/"/g, '""')}"`;
  return value;
}

function downloadCsv(rows: SectorTile[]) {
  const header = [
    "업종 대분류",
    "세분화 섹터",
    "섹터코드",
    "미국 상장지수펀드",
    "미국 대표 종목",
    "한국 매칭 대표주",
    "한국 매칭 상장지수펀드",
    "연관성",
    "연동",
    "미국 등락률",
    "미국 섹터점수",
    "선정 근거",
  ];
  const lines = [
    header.join(","),
    ...rows.map((row) =>
      [
        row.gics_major || "",
        row.sub_sector || "",
        row.sector_code || "",
        usEtfLabel(row) === "-" ? "" : usEtfLabel(row),
        usTickerLabel(row) === "-" ? "" : usTickerLabel(row),
        krPairLabel(row) === "-" ? "" : krPairLabel(row),
        joinList(row.kr_etfs) === "-" ? "" : joinList(row.kr_etfs),
        row.corr_strength || "",
        enabledLabel(row.enabled),
        formatPct(row.us_return_pct),
        formatScore(row.effective_us_score),
        row.memo || "",
      ]
        .map((cell) => csvCell(String(cell)))
        .join(","),
    ),
  ];
  const blob = new Blob(["\uFEFF" + lines.join("\n")], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "us-kr-sector-mapping.csv";
  link.click();
  URL.revokeObjectURL(url);
}

function ResyncNotice() {
  return <p className="muted">데이터 없음 (재동기화 필요)</p>;
}

export function UsSectorHeatmap({
  sectors,
  warning,
  workbook,
}: {
  sectors: SectorTile[];
  warning?: string;
  workbook?: SectorWorkbook;
}) {
  const [view, setView] = useState<SubView>("heatmap");
  const [gics, setGics] = useState("");
  const [corr, setCorr] = useState("");
  const [selected, setSelected] = useState<SectorTile | null>(null);
  const [query, setQuery] = useState("");
  const [mapGics, setMapGics] = useState("");
  const [mapCorr, setMapCorr] = useState("");
  const [enabledFilter, setEnabledFilter] = useState<EnabledFilter>("");
  const [sortKey, setSortKey] = useState<MapSort>("default");
  const detailRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (selected) detailRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [selected]);

  const workbookReady = Boolean(
    workbook?.source_file ||
      workbook?.summary ||
      (workbook?.config_weights && workbook.config_weights.length > 0) ||
      (workbook?.how_to_use && workbook.how_to_use.length > 0) ||
      sectors.some((row) => Array.isArray(row.us_tickers) || Array.isArray(row.kr_names) || row.enabled != null),
  );

  const majors = useMemo(
    () => Array.from(new Set(sectors.map((row) => String(row.gics_major || "")).filter(Boolean))),
    [sectors],
  );

  const heatmapRows = sectors.filter((row) => {
    if (gics && row.gics_major !== gics) return false;
    if (corr && row.corr_strength !== corr) return false;
    return true;
  });

  const mappingRows = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const filtered = sectors.filter((row) => {
      if (mapGics && row.gics_major !== mapGics) return false;
      if (mapCorr && row.corr_strength !== mapCorr) return false;
      if (enabledFilter === "Y" && row.enabled === false) return false;
      if (enabledFilter === "N" && row.enabled !== false) return false;
      if (needle && !searchBlob(row).includes(needle)) return false;
      return true;
    });
    const sorted = [...filtered];
    if (sortKey === "ret-desc") {
      sorted.sort((a, b) => (finiteNumber(b.us_return_pct) ?? -999) - (finiteNumber(a.us_return_pct) ?? -999));
    } else if (sortKey === "ret-asc") {
      sorted.sort((a, b) => (finiteNumber(a.us_return_pct) ?? 999) - (finiteNumber(b.us_return_pct) ?? 999));
    } else if (sortKey === "score-desc") {
      sorted.sort((a, b) => (finiteNumber(b.effective_us_score) ?? -1) - (finiteNumber(a.effective_us_score) ?? -1));
    }
    return sorted;
  }, [sectors, query, mapGics, mapCorr, enabledFilter, sortKey]);

  const summary = workbook?.summary || null;
  const weights = workbook?.config_weights || [];
  const guide = workbook?.how_to_use || [];

  return (
    <section className="card" id="us-sector-panel">
      <h2>미국 세분화 섹터</h2>
      {warning ? <p className="muted">{warning}</p> : null}
      <div className="sector-subviews" role="tablist" aria-label="미국 섹터 보기">
        {SUBVIEWS.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={view === item.id}
            className={view === item.id ? "sector-subview active" : "sector-subview"}
            onClick={() => setView(item.id)}
          >
            {item.label}
          </button>
        ))}
      </div>

      {view === "heatmap" ? (
        <>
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
          <p className="muted">등락률 자료가 없으면 칸에 자료 없음으로 표시하고, 점수는 중간값 50.0을 씁니다. 점수는 50이 중간입니다.</p>
          <div className="sector-grid">
            {heatmapRows.map((row) => {
              const ret = finiteNumber(row.us_return_pct);
              return (
                <button
                  key={row.sector_code}
                  type="button"
                  className={`${heatClass(ret)}${selected?.sector_code === row.sector_code ? " sector-tile-selected" : ""}`}
                  onClick={() => setSelected(row)}
                >
                  <strong>{row.sub_sector || "이름 없는 섹터"}</strong>
                  <span>{ret == null ? "등락률 자료 없음" : formatPct(ret)}</span>
                  <span className="muted">
                    {row.corr_strength || "-"}
                    {fallbackLabel(row.fallback_used) ? ` · ${fallbackLabel(row.fallback_used)}` : ""}
                  </span>
                </button>
              );
            })}
          </div>
          {heatmapRows.length === 0 ? <p className="muted">표시할 섹터가 없습니다.</p> : null}
          {selected ? (
            <div className="sector-detail" ref={detailRef}>
              <h3>
                {selected.sub_sector || "섹터"}
                {selected.sector_code ? ` (${selected.sector_code})` : ""}
              </h3>
              <p>
                업종 대분류 {selected.gics_major || "-"} · 연관성 {selected.corr_strength || "-"} · 연동{" "}
                {enabledLabel(selected.enabled)}
              </p>
              <p>
                {returnMissing(selected.us_return_pct)
                  ? `미국 등락률 자료 없음 · 점수는 중간값 ${formatScore(selected.effective_us_score)}`
                  : `미국 등락률 ${formatPct(selected.us_return_pct)} · 미국 섹터점수 ${formatScore(selected.effective_us_score)}`}
              </p>
              <p>미국 상장지수펀드 {usEtfLabel(selected)}</p>
              <p>미국 대표 종목 {usTickerLabel(selected)}</p>
              <p>한국 매칭 대표주 {krPairLabel(selected)}</p>
              <p>한국 매칭 상장지수펀드 {joinList(selected.kr_etfs)}</p>
              {selected.memo ? <p>선정 근거 {selected.memo}</p> : null}
              {returnMissing(selected.us_return_pct) ? (
                <p>저장된 미국 시세가 없어 등락률을 계산하지 못했습니다. 점수는 오르내림을 반영하지 않은 중간값입니다.</p>
              ) : fallbackLabel(selected.fallback_used) ? (
                <p>대체 시세 {fallbackLabel(selected.fallback_used)}</p>
              ) : null}
            </div>
          ) : null}
        </>
      ) : null}

      {view === "mapping" ? (
        workbookReady ? (
          <>
            <div className="sector-filters">
              <label className="sector-search">
                검색
                <input
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="섹터, 종목, 코드, 메모"
                />
              </label>
              <label>
                업종 대분류
                <select value={mapGics} onChange={(e) => setMapGics(e.target.value)}>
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
                <select value={mapCorr} onChange={(e) => setMapCorr(e.target.value)}>
                  <option value="">전체</option>
                  <option value="상">상</option>
                  <option value="중">중</option>
                  <option value="하">하</option>
                </select>
              </label>
              <label>
                연동
                <select value={enabledFilter} onChange={(e) => setEnabledFilter(e.target.value as EnabledFilter)}>
                  <option value="">전체</option>
                  <option value="Y">사용</option>
                  <option value="N">사용 안 함</option>
                </select>
              </label>
              <label>
                정렬
                <select value={sortKey} onChange={(e) => setSortKey(e.target.value as MapSort)}>
                  <option value="default">기본순</option>
                  <option value="ret-desc">미국 등락률 높은순</option>
                  <option value="ret-asc">미국 등락률 낮은순</option>
                  <option value="score-desc">미국 섹터점수 높은순</option>
                </select>
              </label>
              <button type="button" className="sector-csv" onClick={() => downloadCsv(mappingRows)}>
                표 파일 내려받기
              </button>
            </div>
            <p className="muted">
              표시 {mappingRows.length} / 전체 {sectors.length}개 섹터. 점수는 50이 중간이고, 등락률 자료가 없으면 중간값 50.0을 표시합니다.
            </p>
            <p className="muted sector-scroll-hint">표는 옆으로 밀어 나머지 칸을 볼 수 있습니다.</p>
            <div className="sector-table-wrap">
              <table className="sector-map-table sector-mapping-table">
                <thead>
                  <tr>
                    <th>업종 대분류</th>
                    <th>세분화 섹터</th>
                    <th>미국 상장지수펀드</th>
                    <th>미국 대표 종목</th>
                    <th>한국 매칭 대표주</th>
                    <th>한국 매칭 상장지수펀드</th>
                    <th>연관성</th>
                    <th>연동</th>
                    <th>미국 등락률</th>
                    <th>미국 섹터점수</th>
                    <th>선정 근거</th>
                  </tr>
                </thead>
                <tbody>
                  {mappingRows.map((row) => (
                    <tr key={row.sector_code}>
                      <td>{row.gics_major || "-"}</td>
                      <td>
                        {row.sub_sector || "-"}
                        {row.sector_code ? ` (${row.sector_code})` : ""}
                      </td>
                      <td>{usEtfLabel(row)}</td>
                      <td>{usTickerLabel(row)}</td>
                      <td>{krPairLabel(row)}</td>
                      <td>{joinList(row.kr_etfs)}</td>
                      <td>
                        <span className={corrBadgeClass(row.corr_strength)}>{row.corr_strength || "-"}</span>
                      </td>
                      <td>
                        <span className={row.enabled === false ? "sector-badge sector-badge-off" : "sector-badge sector-badge-on"}>
                          {enabledLabel(row.enabled)}
                        </span>
                      </td>
                      <td>{formatPct(row.us_return_pct)}</td>
                      <td>{formatScoreCell(row)}</td>
                      <td>{row.memo || "-"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="sector-map-cards">
              {mappingRows.map((row) => (
                <article key={`card-${row.sector_code}`} className="sector-map-card">
                  <strong>
                    {row.sub_sector || "섹터"}
                    {row.sector_code ? ` (${row.sector_code})` : ""}
                  </strong>
                  <p>
                    {row.gics_major || "-"} · <span className={corrBadgeClass(row.corr_strength)}>{row.corr_strength || "-"}</span> ·{" "}
                    {enabledLabel(row.enabled)}
                  </p>
                  <p>미국 {usEtfLabel(row)} · {usTickerLabel(row)}</p>
                  <p>한국 {krPairLabel(row)}</p>
                  <p>{row.memo || "선정 근거 없음"}</p>
                  <p>{formatReturnScoreLine(row)}</p>
                </article>
              ))}
            </div>
            {mappingRows.length === 0 ? <p className="muted">조건에 맞는 섹터가 없습니다.</p> : null}
          </>
        ) : (
          <ResyncNotice />
        )
      ) : null}

      {view === "summary" ? (
        workbookReady && summary ? (
          <>
            <div className="sector-kpi-grid">
              <article className="sector-kpi">
                <span className="muted">전체 섹터</span>
                <strong>{summary.total_sectors ?? sectors.length}</strong>
              </article>
              <article className="sector-kpi">
                <span className="muted">연동 사용</span>
                <strong>{summary.enabled_sectors ?? "-"}</strong>
              </article>
              <article className="sector-kpi">
                <span className="muted">연관성 상</span>
                <strong>{summary.high_corr_sectors ?? "-"}</strong>
              </article>
              <article className="sector-kpi">
                <span className="muted">오전 / 익일 미국 가중치</span>
                <strong>
                  {formatWeight(summary.morning_us_weight)} / {formatWeight(summary.nextday_us_weight)}
                </strong>
              </article>
            </div>
            <div className="sector-table-wrap">
              <table className="sector-map-table">
                <thead>
                  <tr>
                    <th>업종 대분류</th>
                    <th>섹터 수</th>
                    <th>연관성 상</th>
                    <th>연동 사용</th>
                  </tr>
                </thead>
                <tbody>
                  {(summary.gics_breakdown || []).map((row) => (
                    <tr key={row.gics_major}>
                      <td>{row.gics_major || "-"}</td>
                      <td>{row.count ?? "-"}</td>
                      <td>{row.high_corr_count ?? "-"}</td>
                      <td>{row.enabled_count ?? "-"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <h3>가중치 설정</h3>
            {weights.length === 0 ? (
              <p className="muted">가중치 표가 없습니다.</p>
            ) : (
              <>
              <p className="muted sector-scroll-hint">표는 옆으로 밀어 나머지 칸을 볼 수 있습니다.</p>
              <div className="sector-table-wrap">
                <table className="sector-map-table sector-weight-table">
                  <thead>
                    <tr>
                      <th>구분</th>
                      <th>항목</th>
                      <th>설정 키</th>
                      <th>엑셀 값</th>
                      <th>현재 설정</th>
                      <th>50% 이상</th>
                      <th>설명</th>
                    </tr>
                  </thead>
                  <tbody>
                    {weights.map((row, idx) => (
                      <tr key={`${row.section || "weight"}-${row.label || idx}`}>
                        <td>{row.section || "-"}</td>
                        <td>{row.label || "-"}</td>
                        <td>{row.setting_key || "-"}</td>
                        <td>{row.excel_value == null ? row.values?.["US 섹터 가중치"] || row.values?.["반영 배수"] || "-" : String(row.excel_value)}</td>
                        <td>{row.runtime_value == null ? "-" : String(row.runtime_value)}</td>
                        <td>
                          {row.meets_half == null ? (
                            "-"
                          ) : (
                            <span className={row.meets_half ? "sector-badge sector-badge-on" : "sector-badge sector-badge-off"}>
                              {row.meets_half ? "충족" : "미충족"}
                            </span>
                          )}
                        </td>
                        <td>{row.values?.["설명"] || row.values?.["운용 설명"] || row.values?.["비고"] || "-"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              </>
            )}
          </>
        ) : (
          <ResyncNotice />
        )
      ) : null}

      {view === "guide" ? (
        workbookReady && guide.length > 0 ? (
          <>
            <p className="muted">
              원본 파일 {workbook?.source_file || "없음"}
              {workbook?.updated_at ? ` · 동기화 ${formatSyncTime(workbook.updated_at)}` : ""}
            </p>
            <div className="sector-table-wrap">
              <table className="sector-map-table sector-guide-table">
                <thead>
                  <tr>
                    <th>단계</th>
                    <th>구분</th>
                    <th>상세 내용</th>
                    <th>비고</th>
                  </tr>
                </thead>
                <tbody>
                  {guide.map((row) => (
                    <tr key={`${row.step}-${row.category}`}>
                      <td>{row.step || "-"}</td>
                      <td>{row.category || "-"}</td>
                      <td>{row.detail || "-"}</td>
                      <td>{row.note || "-"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        ) : (
          <ResyncNotice />
        )
      ) : null}
    </section>
  );
}
