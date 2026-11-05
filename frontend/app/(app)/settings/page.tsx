"use client";

import { IntegrationsForm } from "@/components/IntegrationsForm";
import { Alert, PageHeader } from "@/components/ui";
import { useUser } from "@/components/UserProvider";

export default function SettingsPage() {
  const user = useUser();
  return (
    <>
      <PageHeader title="Settings" description="Integration keys and settings for all clients. Each client can override them on its own page." />
      {user.role !== "admin" && (
        <Alert tone="info" className="mb-6">Only admins can change the all-clients settings. You can set a client&apos;s own values on its client page.</Alert>
      )}
      <IntegrationsForm canEdit={user.role === "admin"} />
    </>
  );
}
