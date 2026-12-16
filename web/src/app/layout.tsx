import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "ai-stock 대시보드",
  description: "Supabase + Vercel 주식 대시보드",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="ko">
      <body>{children}</body>
    </html>
  );
}
