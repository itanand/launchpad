"use client";

import { MapPin } from "lucide-react";
import { useEffect, useState } from "react";

import { ShieldTabs } from "@/components/Shield";
import { Badge, Card, CardHeader, PageHeader, Spinner, formatDate } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { shieldApi } from "@/lib/api";
import type { SignIn, SignInProblem } from "@/lib/types";

const PROBLEM: Record<string, string> = {
  "auth.login_failed": "Wrong password", "auth.2fa_failed": "Wrong 2FA code", "auth.2fa_locked": "2FA locked",
  "auth.sso_failed": "Google sign-in refused", "auth.blocked_network": "Blocked network (admin allowlist)",
  "auth.new_location": "New location",
};

export default function SignInsPage() {
  const user = useUser();
  const [data, setData] = useState<{ sign_ins: SignIn[]; problems: SignInProblem[]; attribution: string } | null>(null);
  useEffect(() => { shieldApi.signIns(200).then(setData).catch(() => setData({ sign_ins: [], problems: [], attribution: "" })); }, []);
  const admin = user.role === "admin";

  return (
    <>
      <PageHeader title="Shield"
        description={admin ? "Every account's sign-ins and failed attempts, with where they came from. A sign-in from a new country is flagged and emailed to the user (and the admins, for admin accounts)."
          : "Your sign-ins and failed attempts, with where they came from."} />
      <ShieldTabs />
      {!data ? <Spinner /> : (
        <div className="grid gap-6 lg:grid-cols-5">
          <Card className="overflow-hidden lg:col-span-3">
            <CardHeader title="Sign-ins" />
            <ul className="divide-y divide-slate-100">
              {data.sign_ins.length === 0 && <li className="px-6 py-4 text-sm text-slate-500">None yet.</li>}
              {data.sign_ins.map((s) => (
                <li key={s.id} className="flex items-start gap-3 px-6 py-3">
                  <MapPin className={s.new_location ? "mt-0.5 size-4 text-amber-500" : "mt-0.5 size-4 text-slate-300"} />
                  <div className="min-w-0 flex-1 text-sm">
                    <div className="flex flex-wrap items-center gap-2">
                      {admin && <span className="font-medium">{s.email}</span>}
                      <span className="font-mono text-xs">{s.ip ?? "unknown"}</span>
                      {s.place && <span className="text-slate-600">{s.place}</span>}
                      {s.new_location && <Badge tone="amber">new location</Badge>}
                      {s.current && <Badge tone="green">this session</Badge>}
                      {!s.current && s.active && <Badge tone="slate">active</Badge>}
                    </div>
                    <div className="text-xs text-slate-500">
                      {formatDate(s.at)} · {s.method === "google" ? "Google" : "password"}{s.mfa ? " + 2FA" : ""}
                      {s.geo?.org && ` · ${s.geo.org}${s.geo.asn ? ` (AS${s.geo.asn})` : ""}`}
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          </Card>
          <Card className="overflow-hidden lg:col-span-2">
            <CardHeader title="Failed and flagged" description="Wrong passwords and codes, refused Google sign-ins, blocked networks, new locations." />
            <ul className="divide-y divide-slate-100">
              {data.problems.length === 0 && <li className="px-6 py-4 text-sm text-slate-500">Nothing recorded.</li>}
              {data.problems.map((p) => (
                <li key={p.id} className="px-6 py-3 text-sm">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone={p.action === "auth.new_location" ? "amber" : "red"}>{PROBLEM[p.action] ?? p.action}</Badge>
                    {admin && <span className="text-slate-700">{p.email ?? "unknown account"}</span>}
                  </div>
                  <div className="mt-0.5 text-xs text-slate-500">
                    {formatDate(p.at)} · <span className="font-mono">{p.ip ?? "?"}</span>{p.place ? ` · ${p.place}` : ""}{p.org ? ` · ${p.org}` : ""}
                  </div>
                </li>
              ))}
            </ul>
          </Card>
        </div>
      )}
      {data?.attribution && <div className="mt-4 text-xs text-slate-400">{data.attribution}. Looked up on Launchpad; addresses are never sent to a third party.</div>}
    </>
  );
}
