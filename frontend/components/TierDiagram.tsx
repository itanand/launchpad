import { Database, Globe, Layers, Lock, Server, Users } from "lucide-react";

import { cx } from "@/components/ui";

type Box = { title: string; items: string[]; icon: React.ComponentType<{ className?: string }>; tone: string; stack?: boolean };

const TONES = {
  web: "from-sky-500/15 to-sky-500/5 ring-sky-400/40 text-sky-700",
  app: "from-brand-500/15 to-brand-500/5 ring-brand-400/40 text-brand-700",
  db: "from-emerald-500/15 to-emerald-500/5 ring-emerald-400/40 text-emerald-700",
  all: "from-violet-500/15 to-brand-500/5 ring-violet-400/40 text-violet-700",
};

const LAYOUTS: Record<1 | 2 | 3, Box[]> = {
  1: [{ title: "Single server", items: ["Nginx + SSL", "bench · gunicorn · workers", "scheduler · socketio", "Redis", "MariaDB"], icon: Server, tone: TONES.all }],
  2: [
    { title: "App server", items: ["Nginx + SSL", "bench · workers", "Redis"], icon: Layers, tone: TONES.app },
    { title: "DB server", items: ["MariaDB", "private IP only", "firewall: app only"], icon: Database, tone: TONES.db },
  ],
  3: [
    { title: "Web server", items: ["Nginx reverse proxy", "SSL termination"], icon: Lock, tone: TONES.web },
    { title: "App server(s)", items: ["bench · workers", "Redis", "shared files"], icon: Layers, tone: TONES.app, stack: true },
    { title: "DB server", items: ["MariaDB", "private network"], icon: Database, tone: TONES.db },
  ],
};

function Arrow({ label }: { label?: string }) {
  return (
    <div className="flex shrink-0 flex-col items-center px-1 text-slate-400">
      {label && <span className="mb-0.5 text-[10px] font-medium uppercase tracking-wide">{label}</span>}
      <svg width="32" height="10" viewBox="0 0 32 10" className="overflow-visible">
        <line x1="0" y1="5" x2="26" y2="5" stroke="currentColor" strokeWidth="1.5" strokeDasharray="3 3" />
        <path d="M26 1 L31 5 L26 9" fill="none" stroke="currentColor" strokeWidth="1.5" />
      </svg>
    </div>
  );
}

export function TierDiagram({ tier, compact = false, className }: { tier: 1 | 2 | 3; compact?: boolean; className?: string }) {
  const boxes = LAYOUTS[tier];
  return (
    <div className={cx("flex items-center justify-center", className)}>
      <div className="flex shrink-0 flex-col items-center text-slate-500">
        <div className="grid size-9 place-items-center rounded-full bg-slate-100 ring-1 ring-slate-200">
          <Users className="size-4" />
        </div>
        {!compact && <span className="mt-1 text-[10px] font-medium uppercase tracking-wide">Users</span>}
      </div>
      <Arrow label={compact ? undefined : "https"} />
      {boxes.map((b, i) => (
        <div key={b.title} className="flex items-center">
          {i > 0 && <Arrow label={compact ? undefined : i === boxes.length - 1 ? "3306" : "http"} />}
          <div className="relative">
            {b.stack && (
              <>
                <div className={cx("absolute inset-0 translate-x-1.5 -translate-y-1.5 rounded-xl bg-gradient-to-br ring-1 opacity-50", b.tone)} />
              </>
            )}
            <div className={cx("relative rounded-xl bg-white bg-gradient-to-br px-3 py-2.5 ring-1", b.tone, compact ? "min-w-20" : "min-w-32")}>
              <div className="flex items-center gap-1.5 text-xs font-semibold">
                <b.icon className="size-3.5" />
                {b.title}
              </div>
              {!compact && (
                <ul className="mt-1.5 space-y-0.5 text-[11px] leading-tight text-slate-600">
                  {b.items.map((it) => (
                    <li key={it}>{it}</li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </div>
      ))}
    </div>
  );
}

export const TIER_INFO: Record<1 | 2 | 3, { name: string; tagline: string; bestFor: string; servers: string; icon: React.ComponentType<{ className?: string }> }> = {
  1: { name: "Single server", tagline: "Everything on one host", bestFor: "Small teams, pilots, staging and UAT", servers: "1 server", icon: Server },
  2: { name: "App + database", tagline: "Database on its own server", bestFor: "Growing teams that want DB isolation and easier scaling", servers: "2 servers", icon: Layers },
  3: { name: "Web / app / database", tagline: "Fully separated layers", bestFor: "Larger deployments, high traffic, multiple app servers", servers: "3+ servers", icon: Globe },
};
