"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { getStoredToken } from "@/lib/api";

export default function HomePage() {
  const router = useRouter();

  useEffect(() => {
    const token = getStoredToken();
    router.replace(token ? "/monitor" : "/login");
  }, [router]);

  return (
    <main className="min-h-screen flex items-center justify-center bg-[#090d16] text-slate-300 font-mono text-sm">
      Iniciando estación Rec-Cam HITL...
    </main>
  );
}
