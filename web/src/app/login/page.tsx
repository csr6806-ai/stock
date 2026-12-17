"use client";

import { FormEvent, useState } from "react";
import { useRouter } from "next/navigation";
import { dashboardVersionLabel } from "@/lib/dashboard-version";

export default function LoginPage() {
  const router = useRouter();
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setLoading(true);
    setError("");
    try {
      const res = await fetch("/api/admin/login", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ password }),
      });
      if (!res.ok) {
        setError("비밀번호가 올바르지 않습니다.");
        return;
      }
      router.replace("/");
      router.refresh();
    } catch {
      setError("로그인 요청 실패");
    } finally {
      setLoading(false);
    }
  }

  return (
    <main className="login-hero">
      <div className="login-hero-inner">
        <h1 className="login-brand">ai-stock</h1>
        <p className="login-version" aria-label="대시보드 UI 버전">
          {dashboardVersionLabel()}
        </p>
        <p className="login-lead">실시간 매매 모니터 · 복기 · 운영 상태를 한 화면에서.</p>
        <form className="login-form" onSubmit={onSubmit}>
          <label className="muted" htmlFor="password">
            관리자 비밀번호
          </label>
          <input
            id="password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
          {error ? <p className="warn">{error}</p> : null}
          <button className="btn primary" type="submit" disabled={loading}>
            {loading ? "확인 중…" : "대시보드 입장"}
          </button>
        </form>
      </div>
    </main>
  );
}
