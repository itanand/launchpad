import { Cpu } from "lucide-react";

import type { PlatformPrereq, VersionPrereq } from "@/lib/types";

/** Prerequisites come from ansible/versions.yml via the backend: one source of truth. */
export async function getPrereqs(): Promise<VersionPrereq[]> {
  const backend = process.env.BACKEND_INTERNAL_URL ?? "http://localhost:8000";
  try {
    const res = await fetch(`${backend}/api/versions`, { next: { revalidate: 300 } });
    if (!res.ok) return [];
    return (await res.json()).versions ?? [];
  } catch {
    return [];
  }
}

const ROWS: [keyof PlatformPrereq, string][] = [
  ["python", "Python"],
  ["node", "Node.js"],
  ["mariadb", "MariaDB"],
  ["redis", "Redis"],
  ["yarn", "Yarn"],
  ["wkhtmltopdf", "wkhtmltopdf"],
];

export function Prerequisites({ versions }: { versions: VersionPrereq[] }) {
  if (versions.length === 0) return null;
  return (
    <section id="prerequisites" className="mx-auto max-w-7xl scroll-mt-10 px-6 py-24">
      <div className="max-w-2xl">
        <p className="text-sm font-semibold text-brand-600">Prerequisites</p>
        <h2 className="mt-2 text-3xl font-semibold tracking-tight text-slate-900 sm:text-4xl">What each Frappe version runs on</h2>
        <p className="mt-4 text-lg text-slate-600">
          From 8848 Digital&apos;s DevOps runbooks. Launchpad installs exactly these versions, directly on the servers
          (no containers), and preflight rejects servers on an unsupported Ubuntu release. Every server needs at least
          1 vCPU, 2 GB RAM and 24 GB disk. For production, 4 vCPU, 8 GB RAM and a 40 GB+ SSD are recommended.
        </p>
      </div>
      <div className="mt-14 grid gap-6 lg:grid-cols-2">
        {versions.map((v) => (
          <div key={v.value} className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
            <div className="flex items-center justify-between gap-4 bg-gradient-to-r from-slate-950 to-slate-800 px-6 py-5 text-white">
              <div className="flex items-center gap-3">
                <div className="grid size-10 place-items-center rounded-xl bg-white/10 ring-1 ring-white/15">
                  <Cpu className="size-5 text-slate-300" />
                </div>
                <div>
                  <div className="font-semibold">{v.label}</div>
                  <div className="font-mono text-xs text-slate-400">{v.value}</div>
                </div>
              </div>
              <div className="flex flex-wrap justify-end gap-1.5">
                {v.platforms.map((p) => (
                  <span key={p.os} className="rounded-full bg-emerald-400/15 px-2.5 py-0.5 text-xs font-medium text-emerald-300 ring-1 ring-emerald-400/30">
                    {p.os}
                  </span>
                ))}
              </div>
            </div>
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
                  <th className="px-6 py-3">Component</th>
                  {v.platforms.map((p) => (
                    <th key={p.os} className="px-6 py-3">
                      {p.os}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {ROWS.map(([key, label]) => (
                  <tr key={key}>
                    <td className="px-6 py-3 font-medium text-slate-700">{label}</td>
                    {v.platforms.map((p) => (
                      <td key={p.os} className="px-6 py-3 font-mono text-slate-900">
                        {p[key]}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
      </div>
    </section>
  );
}
