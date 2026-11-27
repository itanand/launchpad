"use client";

import { usePathname, useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState } from "react";

import { ApiError, auth } from "@/lib/api";
import type { Me } from "@/lib/types";

const UserContext = createContext<{ user: Me; reload: () => Promise<void> } | null>(null);

export function useUser(): Me {
  const ctx = useContext(UserContext);
  if (!ctx) throw new Error("useUser must be used inside <UserProvider>");
  return ctx.user;
}

/** Refetch the signed-in user (after changing the password or turning on 2FA). */
export function useReloadUser(): () => Promise<void> {
  const ctx = useContext(UserContext);
  if (!ctx) throw new Error("useReloadUser must be used inside <UserProvider>");
  return ctx.reload;
}

// Where users finish account setup (forced password change, admin 2FA).
export const ACCOUNT_PATH = "/account";

export function UserProvider({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const [user, setUser] = useState<Me | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setUser(await auth.me());
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        // Stale/expired or signed-out session: clear it and go to login.
        await auth.logout().catch(() => undefined);
        router.replace("/login");
      } else if (err instanceof ApiError && err.status === 403) {
        setError(err.message);
      } else {
        setError("Could not reach the API. Is the backend running?");
      }
    }
  }, [router]);

  useEffect(() => {
    load();
  }, [load]);

  // Until the password is changed (and admins have 2FA), only the Account page is usable.
  useEffect(() => {
    if (user?.setup_required && pathname !== ACCOUNT_PATH) router.replace(ACCOUNT_PATH);
  }, [user, pathname, router]);

  if (error) return <p className="p-8 text-red-700">{error}</p>;
  if (!user) return <p className="p-8 text-slate-500">Loading…</p>;
  if (user.setup_required && pathname !== ACCOUNT_PATH) return <p className="p-8 text-slate-500">Loading…</p>;
  return <UserContext.Provider value={{ user, reload: load }}>{children}</UserContext.Provider>;
}
