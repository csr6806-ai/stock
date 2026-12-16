"use client";

import { FormEvent, useState } from "react";
import { useRouter } from "next/navigation";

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
    <main className="shell" style={{ maxWidth: 420, paddingTop: "12vh" }}>
      <div className="card">
        <h1 style={{ margin: "0 0 0.35rem", fontSize: "1.35rem" }}>ai-stock</h1>
        <p className="muted" style={{ marginTop: 0 }}>
          관리자 비밀번호로 대시보드에 접속합니다.
        </p>
        <form onSubmit={onSubmit} style={{ display: "grid", gap: "0.75rem" }}>
          <label className="muted" htmlFor="password">
            비밀번호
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
            {loading ? "확인 중…" : "로그인"}
          </button>
        </form>
      </div>
    </main>
  );
}
