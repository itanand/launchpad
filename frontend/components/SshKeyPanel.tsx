"use client";

import { KeyRound, RefreshCw, ShieldCheck } from "lucide-react";
import { useEffect, useState } from "react";

import { CodeBlock, CopyButton } from "@/components/runs";
import { Alert, Button, Card, Kbd, Spinner, cx, formatDate } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError, clientsApi } from "@/lib/api";
import type { SshKey } from "@/lib/types";

const TABS = ["Add the key", "Passwordless sudo", "Check it"] as const;

export function SshKeyPanel({ clientId, sshUser = "ubuntu" }: { clientId: string; sshUser?: string }) {
  const user = useUser();
  const [key, setKey] = useState<SshKey | null>(null);
  const [tab, setTab] = useState<(typeof TABS)[number]>(TABS[0]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    clientsApi.sshKey(clientId).then(setKey).catch(() => setError("Could not load the key"));
  }, [clientId]);

  async function generate(rotate: boolean) {
    if (rotate && !confirm("Rotate this client's key? The current key stops working for Launchpad once you replace it on the servers.")) return;
    setBusy(true);
    setError(null);
    try {
      setKey(rotate ? await clientsApi.rotateKey(clientId) : await clientsApi.generateKey(clientId));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not generate the key");
    } finally {
      setBusy(false);
    }
  }

  if (!key) return <Card className="p-6">{error ? <Alert tone="error">{error}</Alert> : <Spinner label="Loading key…" />}</Card>;

  if (!key.exists) {
    return (
      <Card className="p-6">
        <div className="flex items-center gap-3">
          <div className="grid size-10 place-items-center rounded-xl bg-amber-50 text-amber-600">
            <KeyRound className="size-5" />
          </div>
          <div className="flex-1">
            <h3 className="font-semibold">No SSH key yet</h3>
            <p className="text-sm text-slate-500">Launchpad generates one. You never upload a private key.</p>
          </div>
          <Button onClick={() => generate(false)} loading={busy}>
            Generate key
          </Button>
        </div>
        {error && <Alert tone="error" className="mt-4">{error}</Alert>}
      </Card>
    );
  }

  const pub = key.public_key!;
  const commands: Record<(typeof TABS)[number], string> = {
    "Add the key": `# On each server, as ${sshUser}:\nmkdir -p ~/.ssh && chmod 700 ~/.ssh\necho '${pub}' >> ~/.ssh/authorized_keys\nchmod 600 ~/.ssh/authorized_keys`,
    "Passwordless sudo": `# Ubuntu cloud images already allow this for "ubuntu". Otherwise:\necho '${sshUser} ALL=(ALL) NOPASSWD:ALL' | sudo tee /etc/sudoers.d/launchpad\nsudo chmod 440 /etc/sudoers.d/launchpad`,
    "Check it": `# On the server: the key is installed if this prints its fingerprint\nssh-keygen -lf ~/.ssh/authorized_keys | grep ${key.comment}\n\n# Expected fingerprint:\n# ${key.fingerprint}`,
  };

  return (
    <Card className="overflow-hidden">
      <div className="relative overflow-hidden bg-gradient-to-br from-slate-900 to-slate-950 p-6 text-white">
        <div className="absolute -top-16 -right-16 size-48 rounded-full bg-brand-600/30 blur-3xl" />
        <div className="relative flex flex-wrap items-start justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="grid size-10 place-items-center rounded-xl bg-white/10 text-brand-200 ring-1 ring-white/10">
              <KeyRound className="size-5" />
            </div>
            <div>
              <h3 className="font-semibold">Launchpad SSH key</h3>
              <p className="text-sm text-slate-400">
                ed25519 · <span className="font-mono">{key.comment}</span>
                {key.created_at && <> · created {formatDate(key.created_at)}</>}
              </p>
            </div>
          </div>
          {user.role === "admin" && (
            <button onClick={() => generate(true)} disabled={busy} className="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs text-slate-300 ring-1 ring-white/15 hover:bg-white/10 disabled:opacity-50">
              <RefreshCw className={cx("size-3.5", busy && "animate-spin")} /> Rotate
            </button>
          )}
        </div>
        <div className="relative mt-5 flex items-center gap-3 rounded-xl bg-black/40 p-3 ring-1 ring-white/10">
          <code className="min-w-0 flex-1 truncate font-mono text-xs text-slate-200" title={pub}>
            {pub}
          </code>
          <CopyButton text={pub} label="Copy public key" />
        </div>
        <div className="relative mt-3 flex items-center gap-1.5 text-xs text-slate-400">
          <ShieldCheck className="size-3.5 text-emerald-400" /> The private key is encrypted at rest and never leaves Launchpad.
          <span className="ml-auto font-mono">{key.fingerprint}</span>
        </div>
      </div>
      <div className="p-6">
        <p className="mb-4 text-sm text-slate-600">
          Add this public key to <Kbd>~/.ssh/authorized_keys</Kbd> for the SSH user on <strong>every server</strong> of this client, then run preflight.
        </p>
        <div className="mb-3 flex gap-1 rounded-lg bg-slate-100 p-1 text-sm">
          {TABS.map((t) => (
            <button key={t} onClick={() => setTab(t)} className={cx("flex-1 rounded-md px-3 py-1.5 font-medium transition", tab === t ? "bg-white text-slate-900 shadow-sm" : "text-slate-500 hover:text-slate-800")}>
              {t}
            </button>
          ))}
        </div>
        <CodeBlock code={commands[tab]} />
        {error && <Alert tone="error" className="mt-4">{error}</Alert>}
      </div>
    </Card>
  );
}
