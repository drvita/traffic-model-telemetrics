"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import {
  clearSession,
  fetchCurrentOperator,
  getStoredOperator,
  getStoredToken,
} from "@/lib/api";
import type { Operator } from "@/lib/types";

export function useOperatorSession() {
  const router = useRouter();
  const [operator, setOperator] = useState<Operator | null>(null);
  const [ready, setReady] = useState<boolean>(false);

  const handleLogout = useCallback(() => {
    clearSession();
    setOperator(null);
    router.replace("/login");
  }, [router]);

  useEffect(() => {
    const token = getStoredToken();
    if (!token) {
      router.replace("/login");
      return;
    }

    const cached = getStoredOperator();
    let cancelled = false;

    if (cached) {
      void Promise.resolve().then(() => {
        if (!cancelled) {
          setOperator(cached);
        }
      });
    }

    fetchCurrentOperator()
      .then((fresh) => {
        if (cancelled) return;
        setOperator(fresh);
        setReady(true);
      })
      .catch(() => {
        if (cancelled) return;
        clearSession();
        router.replace("/login");
      });

    return () => {
      cancelled = true;
    };
  }, [router]);

  return { operator, ready, handleLogout };
}
