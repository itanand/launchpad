"use client";

import { Building2, CalendarRange, Cloud, Globe, Siren, Calculator, Eye, DollarSign, FileText, HeartPulse, Settings, TrendingDown, LayoutDashboard, Users, LogOut, Menu, PlayCircle, Plus, Rocket, ShieldCheck, ShieldHalf, X } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useState } from "react";

import { Logo } from "@/components/brand";
import { cx } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { auth } from "@/lib/api";

const NAV = [
  { href: "/dashboard", label: "Dashboard", icon: LayoutDashboard },
  { href: "/clients", label: "Clients", icon: Building2 },
  { href: "/intakes", label: "Sizing", icon: Calculator },
  { href: "/costs", label: "Cloud costs", icon: DollarSign },
  { href: "/optimization", label: "Optimization", icon: TrendingDown },
  { href: "/infrastructure", label: "Infrastructure", icon: Cloud },
  { href: "/deployments", label: "Deployments", icon: Rocket },
  { href: "/existing", label: "Existing setups", icon: Eye },
  { href: "/hosting", label: "App hosting", icon: Globe },
  { href: "/runs", label: "Runs", icon: PlayCircle },
  { href: "/monitoring", label: "Monitoring", icon: HeartPulse },
  { href: "/incidents", label: "Incidents", icon: Siren },
  { href: "/security", label: "Security", icon: ShieldHalf },
  { href: "/reports", label: "Reports", icon: FileText },
  { href: "/monthly-reports", label: "Monthly reports", icon: CalendarRange },
];
const ADMIN_NAV = [
  { href: "/users", label: "Users", icon: Users },
  { href: "/settings", label: "Settings", icon: Settings },
  { href: "/audit", label: "Audit log", icon: ShieldCheck },
];

function initials(name: string) {
  return name
    .split(/\s+/)
    .map((p) => p[0])
    .join("")
    .slice(0, 2)
    .toUpperCase();
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const user = useUser();
  const pathname = usePathname();
  const router = useRouter();
  const [open, setOpen] = useState(false);

  async function logout() {
    await auth.logout().catch(() => undefined);
    router.replace("/login");
    router.refresh();
  }

  const sidebar = (
    <div className="flex h-full flex-col bg-slate-950 text-slate-300">
      <div className="flex h-16 items-center px-5">
        <Link href="/dashboard" onClick={() => setOpen(false)}>
          <Logo dark />
        </Link>
      </div>
      <div className="px-3">
        <Link
          href="/deployments/new"
          onClick={() => setOpen(false)}
          className="mb-4 flex items-center justify-center gap-2 rounded-lg bg-brand-600 px-3 py-2 text-sm font-medium text-white shadow-lg shadow-brand-900/40 transition hover:bg-brand-500"
        >
          <Plus className="size-4" /> New deployment
        </Link>
      </div>
      <nav className="flex-1 space-y-0.5 px-3">
        {[...NAV, ...(user.role === "admin" ? ADMIN_NAV : [])].map(({ href, label, icon: Icon }) => {
          const active = pathname === href || pathname.startsWith(href + "/");
          return (
            <Link
              key={href}
              href={href}
              onClick={() => setOpen(false)}
              className={cx(
                "group flex items-center gap-3 rounded-lg px-3 py-2 text-sm transition",
                active ? "bg-white/10 font-medium text-white" : "hover:bg-white/5 hover:text-white",
              )}
            >
              <Icon className={cx("size-4", active ? "text-brand-300" : "text-slate-500 group-hover:text-slate-300")} />
              {label}
            </Link>
          );
        })}
      </nav>
      <div className="border-t border-white/10 p-3">
        <div className="flex items-center gap-3 rounded-lg px-2 py-2">
          <div className="grid size-9 place-items-center rounded-full bg-gradient-to-br from-brand-500 to-violet-600 text-xs font-semibold text-white">
            {initials(user.full_name)}
          </div>
          <div className="min-w-0 flex-1">
            <div className="truncate text-sm font-medium text-white">{user.full_name}</div>
            <div className="truncate text-xs text-slate-500 capitalize">{user.role}</div>
          </div>
          <button onClick={logout} title="Sign out" className="rounded-md p-1.5 text-slate-500 hover:bg-white/10 hover:text-white">
            <LogOut className="size-4" />
          </button>
        </div>
      </div>
    </div>
  );

  return (
    <div className="min-h-screen">
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-64 lg:block">{sidebar}</aside>

      {/* Mobile */}
      <div className="sticky top-0 z-20 flex h-14 items-center justify-between border-b border-slate-200 bg-white/80 px-4 backdrop-blur lg:hidden">
        <Logo />
        <button onClick={() => setOpen(true)} className="rounded-md p-2 text-slate-600 hover:bg-slate-100" aria-label="Open menu">
          <Menu className="size-5" />
        </button>
      </div>
      {open && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="absolute inset-0 bg-slate-950/50" onClick={() => setOpen(false)} />
          <div className="absolute inset-y-0 left-0 w-64">{sidebar}</div>
          <button onClick={() => setOpen(false)} className="absolute top-4 left-66 rounded-md bg-white p-1.5" aria-label="Close menu">
            <X className="size-4" />
          </button>
        </div>
      )}

      <main className="lg:pl-64">
        <div className="mx-auto max-w-6xl px-4 py-8 sm:px-8 lg:py-10">{children}</div>
      </main>
    </div>
  );
}

export function ComingSoon({ title, phase, description }: { title: string; phase: number; description?: string }) {
  return (
    <div className="animate-fade-in">
      <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
      <div className="mt-6 rounded-2xl border border-dashed border-slate-300 bg-white/60 px-6 py-16 text-center">
        <div className="mx-auto mb-3 w-fit rounded-full bg-brand-50 px-3 py-1 text-xs font-medium text-brand-700">Phase {phase}</div>
        <p className="text-slate-600">{description ?? `${title} arrive in Phase ${phase}.`}</p>
      </div>
    </div>
  );
}
