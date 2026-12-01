"use client";

import { ArrowLeft, ExternalLink, Mail } from "lucide-react";
import Link from "next/link";
import { use, useEffect, useState } from "react";

import { RequestStatus } from "@/components/portal";
import { Alert, Card, PageHeader, Spinner, formatDate } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { portalApi, type PortalRequest } from "@/lib/portal";

const DONE = ["succeeded", "failed", "refused"];

export default function RequestPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [req, setReq] = useState<PortalRequest | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let stop = false;
    const tick = () => portalApi.request(id).then((r) => {
      if (stop) return;
      setReq(r);
      if (!DONE.includes(r.status)) setTimeout(tick, 4000);
    }).catch((e) => setError(e instanceof ApiError ? e.message : "Could not load this request"));
    tick();
    return () => {
      stop = true;
    };
  }, [id]);

  if (error) return <Alert tone="error">{error}</Alert>;
  if (!req) return <Spinner />;
  const ok = req.status === "succeeded";

  return (
    <>
      <Link href="/portal" className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900"><ArrowLeft className="size-4" /> Your websites</Link>
      <PageHeader title={`${req.label}: ${req.site_name}`} description={`Asked for ${formatDate(req.created_at)}${req.requested_by ? ` by ${req.requested_by}` : ""}`} />
      <Card className="max-w-xl space-y-5 p-6">
        <RequestStatus req={req} />
        {req.message && (
          <Alert tone={ok ? "success" : req.status === "failed" ? "error" : req.status === "refused" ? "warning" : "info"}>{req.message}</Alert>
        )}
        {ok && req.op === "site_add" && (
          <div className="space-y-2 text-sm">
            <a href={`https://${req.site_name}`} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1.5 font-medium hover:underline">
              <ExternalLink className="size-4" /> Open {req.site_name}
            </a>
            <p className="flex items-center gap-1.5 text-slate-600">
              <Mail className="size-4" />
              {req.email?.sent ? "The first user has an email to choose their password."
                : "We couldn't email the first user. They can use \"Forgot password\" on the sign-in page, or ask your 8848 Digital team."}
            </p>
          </div>
        )}
        {!DONE.includes(req.status) && <p className="text-xs text-slate-500">You can leave this page; the launch carries on.</p>}
      </Card>
    </>
  );
}
