"use client";

import { AppWindow, ArrowRightLeft, Bell, Building2, CalendarRange, ChevronRight, Cloud, Globe, Siren, Calculator, Eye, DollarSign, FileText, HeartPulse, Settings, TrendingDown, LayoutDashboard, Users, LogOut, Menu, PlayCircle, Plus, Rocket, ShieldCheck, ShieldHalf, X } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useState } from "react";

import { Logo, LogoMark } from "@/components/brand";
import { SignInBadge } from "@/components/Shield";
import { cx } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { auth } from "@/lib/api";
import { isClientRole } from "@/lib/types";

type NavItem = { href: string; label: string; icon: React.ComponentType<{ className?: string }> };

// Grouped by what an engineer is doing: plan, deploy, operate, report.
const GROUPS: { label: string | null; items: NavItem[]; admin?: boolean }[] = [
  { label: null, items: [
    { href: "/dashboard", label: "Overview", icon: LayoutDashboard },
    { href: "/clients", label: "Clients", icon: Building2 },
  ] },
  { label: "Plan", items: [
    { href: "/intakes", label: "Sizing", icon: Calculator },
    { href: "/costs", label: "Cloud costs", icon: DollarSign },
    { href: "/infrastructure", label: "Infrastructure", icon: Cloud },
  ] },
  { label: "Deploy", items: [
    { href: "/deployments", label: "Deployments", icon: Rocket },
    { href: "/existing", label: "Existing setups", icon: Eye },
    { href: "/migrations", label: "Migrations", icon: ArrowRightLeft },
    { href: "/hosting", label: "App hosting", icon: Globe },
    { href: "/runs", label: "Runs", icon: PlayCircle },
  ] },
  { label: "Operate", items: [
    { href: "/monitoring", label: "Monitoring", icon: HeartPulse },
    { href: "/incidents", label: "Incidents", icon: Siren },
    { href: "/shield", label: "Shield", icon: ShieldHalf },
    { href: "/optimization", label: "Optimization", icon: TrendingDown },
  ] },
  { label: "Report", items: [
    { href: "/reports", label: "Handover reports", icon: FileText },
    { href: "/monthly-reports", label: "Monthly reports", icon: CalendarRange },
  ] },
  { label: "Admin", admin: true, items: [
    { href: "/users", label: "Users", icon: Users },
    { href: "/settings", label: "Settings", icon: Settings },
    { href: "/audit", label: "Audit log", icon: ShieldCheck },
  ] },
];
// Phase 21: what a client's own users see (the client portal).
const CLIENT_GROUPS: typeof GROUPS = [
  { label: null, items: [
    { href: "/portal", label: "Your websites", icon: AppWindow },
    { href: "/portal/users", label: "People", icon: Users },
  ] },
];
const ALL = [...GROUPS, ...CLIENT_GROUPS].flatMap((g) => g.items.map((i) => ({ ...i, group: g.label })));
const ROLE_LABEL: Record<string, string> = { client_admin: "Portal admin", client_viewer: "Viewer" };

function initials(name: string) {
  return name
    .split(/\s+/)
    .map((p) => p[0])
    .join("")
    .slice(0, 2)
    .toUpperCase();
}

const isActive = (pathname: string, href: string) => pathname === href || pathname.startsWith(href + "/");

/** "Deploy › App hosting › Details" from the current path. */
function Breadcrumb({ pathname }: { pathname: string }) {
  const item = [...ALL].sort((a, b) => b.href.length - a.href.length).find((i) => isActive(pathname, i.href));
  const rest = item ? pathname.slice(item.href.length).split("/").filter(Boolean) : [];
  const tail = rest[0] === "new" ? "New" : rest[0] === "launch" ? "Launch a website" : rest.length ? "Details" : null;
  return (
    <nav className="flex min-w-0 items-center gap-1.5 text-sm" aria-label="Breadcrumb">
      {item?.group && <span className="hidden text-slate-400 sm:inline">{item.group}</span>}
      {item?.group && <ChevronRight className="hidden size-3.5 text-slate-300 sm:inline" />}
      {item && (tail ? (
        <Link href={item.href} className="truncate text-slate-500 hover:text-slate-900">{item.label}</Link>
      ) : <span className="truncate font-medium text-slate-900">{item.label}</span>)}
      {tail && <ChevronRight className="size-3.5 text-slate-300" />}
      {tail && <span className="truncate font-medium text-slate-900">{tail}</span>}
    </nav>
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const user = useUser();
  const pathname = usePathname();
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const client = isClientRole(user.role);
  const home = client ? "/portal" : "/dashboard";
  const groups = client ? CLIENT_GROUPS : GROUPS.filter((g) => !g.admin || user.role === "admin");

  async function logout() {
    await auth.logout().catch(() => undefined);
    router.replace("/login");
    router.refresh();
  }

  const sidebar = (
    <div className="flex h-full flex-col border-r border-white/[0.06] bg-slate-950 text-slate-400">
      <div className="flex h-14 items-center px-4">
        <Link href={home} onClick={() => setOpen(false)}>
          <Logo dark />
        </Link>
      </div>
      {client && user.client_name && <div className="truncate px-5 pb-2 text-xs text-slate-500">{user.client_name}</div>}
      {(!client || user.role === "client_admin") && (
        <div className="px-3 pb-2">
          <Link
            href={client ? "/portal/launch" : "/deployments/new"}
            onClick={() => setOpen(false)}
            className="flex h-9 items-center justify-center gap-2 rounded-md bg-white px-3 text-sm font-medium text-slate-950 transition hover:bg-slate-200"
          >
            <Plus className="size-4" /> {client ? "Launch a website" : "New deployment"}
          </Link>
        </div>
      )}
      <nav className="flex-1 space-y-4 overflow-y-auto px-3 py-2">
        {groups.map((g) => (
          <div key={g.label ?? "main"}>
            {g.label && <div className="mb-1.5 px-2.5 text-[11px] font-medium uppercase tracking-wider text-slate-600">{g.label}</div>}
            <div className="space-y-px">
              {g.items.map(({ href, label, icon: Icon }) => {
                const active = href === "/portal" ? pathname === href || pathname.startsWith("/portal/requests") : isActive(pathname, href);
                return (
                  <Link
                    key={href}
                    href={href}
                    onClick={() => setOpen(false)}
                    className={cx(
                      "group relative flex items-center gap-2.5 rounded-md px-2.5 py-[5px] text-[13.5px] transition-colors",
                      active ? "bg-white/[0.08] font-medium text-white" : "hover:bg-white/[0.04] hover:text-slate-100",
                    )}
                  >
                    {active && <span className="absolute inset-y-1 -left-3 w-0.5 rounded-r bg-white" />}
                    <Icon className={cx("size-4", active ? "text-white" : "text-slate-500 group-hover:text-slate-300")} />
                    {label}
                  </Link>
                );
              })}
            </div>
          </div>
        ))}
      </nav>
      <div className="border-t border-white/[0.06] p-3">
        <div className="flex items-center gap-3 rounded-md px-1.5 py-1.5">
          <div className="grid size-8 place-items-center rounded-full bg-white/10 text-xs font-semibold text-white ring-1 ring-white/15">
            {initials(user.full_name)}
          </div>
          <Link href="/account" onClick={() => setOpen(false)} className="min-w-0 flex-1 rounded hover:text-white" title="Your account: password, two-factor sign-in, sessions">
            <div className="truncate text-[13px] font-medium text-white">{user.full_name}</div>
            <div className="truncate text-xs text-slate-500 capitalize">{ROLE_LABEL[user.role] ?? user.role}{user.totp_enabled ? " · 2FA on" : ""}</div>
          </Link>
          <button onClick={logout} title="Sign out" className="rounded-md p-1.5 text-slate-500 hover:bg-white/10 hover:text-white">
            <LogOut className="size-4" />
          </button>
        </div>
      </div>
    </div>
  );

  return (
    <div className="min-h-screen">
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-60 lg:block">{sidebar}</aside>

      {open && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="absolute inset-0 bg-slate-950/60 backdrop-blur-sm" onClick={() => setOpen(false)} />
          <div className="absolute inset-y-0 left-0 w-64">{sidebar}</div>
          <button onClick={() => setOpen(false)} className="absolute top-3 left-66 rounded-md bg-white p-1.5" aria-label="Close menu">
            <X className="size-4" />
          </button>
        </div>
      )}

      <div className="lg:pl-60">
        <header className="sticky top-0 z-20 flex h-14 items-center gap-3 border-b border-slate-200 bg-white/85 px-4 backdrop-blur-md sm:px-8">
          <button onClick={() => setOpen(true)} className="-ml-1 rounded-md p-1.5 text-slate-600 hover:bg-slate-100 lg:hidden" aria-label="Open menu">
            <Menu className="size-5" />
          </button>
          <span className="lg:hidden"><LogoMark className="size-7" /></span>
          <Breadcrumb pathname={pathname} />
          <div className="ml-auto flex items-center gap-2">
            <SignInBadge />
            {!client && (
              <Link href="/incidents" className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-900" title="Incidents">
                <Bell className="size-4" />
              </Link>
            )}
          </div>
        </header>
        <main className="mx-auto max-w-[1200px] px-4 py-8 sm:px-8 lg:py-10">{children}</main>
      </div>
    </div>
  );
}

export function ComingSoon({ title, phase, description }: { title: string; phase: number; description?: string }) {
  return (
    <div className="animate-fade-in">
      <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
      <div className="mt-6 rounded-xl border border-dashed border-slate-300 bg-white px-6 py-16 text-center">
        <div className="mx-auto mb-3 w-fit rounded-md border border-slate-200 px-2 py-0.5 text-xs font-medium text-slate-600">Phase {phase}</div>
        <p className="text-slate-600">{description ?? `${title} arrive in Phase ${phase}.`}</p>
      </div>
    </div>
  );
}
