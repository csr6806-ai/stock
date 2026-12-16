import { redirect } from "next/navigation";
import { isAdminAuthenticated } from "@/lib/admin-session";
import { DashboardClient } from "@/app/dashboard-client";

export default async function HomePage() {
  if (!(await isAdminAuthenticated())) {
    redirect("/login");
  }
  return <DashboardClient />;
}
