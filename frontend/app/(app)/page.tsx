"use client";

import { useUser } from "@/components/UserProvider";

const FLOW = [
  "Validate inventory and secrets",
  "Preflight checks",
  "Plan (ansible --check --diff)",
  "Approval gate",
  "Execute with live, masked logs",
  "Post-install verification",
  "Handover report",
];

export default function DashboardPage() {
  const user = useUser();
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">Welcome, {user.full_name}</h1>
        <p className="mt-1 text-slate-500">Signed in as {user.email}</p>
      </div>
      <section className="rounded-xl border border-slate-200 bg-white p-6">
        <h2 className="font-medium">How a deployment runs</h2>
        <ol className="mt-3 list-decimal space-y-1 pl-5 text-sm text-slate-600">
          {FLOW.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ol>
      </section>
    </div>
  );
}
