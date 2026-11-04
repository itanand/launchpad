"use client";

import { useRouter } from "next/navigation";
import { createContext, useContext, useEffect, useState } from "react";

import { ApiError, auth } from "@/lib/api";
import type { User } from "@/lib/types";

const UserContext = createContext<User | null>(null);

export function useUser(): User {
  const user = useContext(UserContext);
  if (!user) throw new Error("useUser must be used inside <UserProvider>");
  return user;
}

export function UserProvider({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    auth
      .me()
      .then(setUser)
      .catch(async (err) => {
        if (err instanceof ApiError && err.status === 401) {
          // Stale/expired cookie: clear it and go to login.
          await auth.logout().catch(() => undefined);
          router.replace("/login");
        } else {
          setError("Could not reach the API. Is the backend running?");
        }
      });
  }, [router]);

  if (error) return <p className="p-8 text-red-700">{error}</p>;
  if (!user) return <p className="p-8 text-slate-500">Loading…</p>;
  return <UserContext.Provider value={user}>{children}</UserContext.Provider>;
}
