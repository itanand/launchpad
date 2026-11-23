"use client";

import { useEffect, useState } from "react";

import { SecurityOpRunView } from "@/components/SecurityOps";
import { securityApi } from "@/lib/api";
import type { Run } from "@/lib/types";

/** Loads whether the deployment is production (admin approval, downtime window), then shows the run. */
export function SecurityOpRunLoader({ run }: { run: Run }) {
  const [production, setProduction] = useState(false);
  useEffect(() => {
    securityApi.forDeployment(run.deployment_id).then((s) => setProduction(s.production)).catch(() => setProduction(false));
  }, [run.deployment_id]);
  return <SecurityOpRunView run={run} production={production} />;
}
