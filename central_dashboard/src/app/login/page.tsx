"use client";

import { FormEvent, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Eye, EyeOff, Lock, Mail, Radio, ShieldAlert } from "lucide-react";
import { checkBackendHealth, getStoredToken, loginOperator } from "@/lib/api";

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [apiHealth, setApiHealth] = useState<{ checked: boolean; ok: boolean; latencyMs: number }>({
    checked: false,
    ok: false,
    latencyMs: 0,
  });

  const isDevBuild = process.env.NODE_ENV !== "production";

  useEffect(() => {
    if (getStoredToken()) {
      router.replace("/monitor");
      return;
    }
    checkBackendHealth().then((res) => {
      setApiHealth({ checked: true, ok: res.status, latencyMs: res.latencyMs });
    });
  }, [router]);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);
    setSubmitting(true);
    try {
      await loginOperator(email.trim(), password);
      router.replace("/monitor");
    } catch (err) {
      setErrorMessage(
        err instanceof Error ? err.message : "No se pudo autenticar contra el servidor central."
      );
    } finally {
      setSubmitting(false);
    }
  };

  const fillDemoCredentials = () => {
    setEmail("admin@reccam.local");
    setPassword("Admin1234!");
    setErrorMessage(null);
  };

  return (
    <div className="min-h-screen bg-[#090d16] tactical-grid flex flex-col justify-between p-4 sm:p-6">
      <div className="max-w-5xl w-full mx-auto flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono text-slate-400">
        <div className="flex items-center gap-2">
          <span className="h-2 w-2 rounded-full bg-red-500" />
          <span className="text-slate-200 font-semibold">REC-CAM CENTRAL MONITOR</span>
          <span className="px-1.5 py-0.5 rounded bg-slate-900 border border-slate-800 text-slate-400">
            PWA HITL
          </span>
        </div>
        <div
          className={`flex items-center gap-1.5 px-2.5 py-1 rounded border ${
            !apiHealth.checked
              ? "border-slate-800 bg-slate-900 text-slate-400"
              : apiHealth.ok
                ? "border-emerald-500/40 bg-emerald-950/30 text-emerald-300"
                : "border-red-500/40 bg-red-950/30 text-red-300"
          }`}
        >
          <Radio className="w-3 h-3" aria-hidden="true" />
          <span>
            {!apiHealth.checked
              ? "Verificando Central Server..."
              : apiHealth.ok
                ? `CENTRAL API ONLINE (${apiHealth.latencyMs}ms)`
                : "CENTRAL API NO DISPONIBLE"}
          </span>
        </div>
      </div>

      <main className="w-full max-w-md mx-auto my-8">
        <div className="rounded-xl bg-[#111827] border border-slate-800 shadow-2xl p-6 sm:p-8 space-y-6">
          <div className="space-y-2 text-center">
            <div className="w-12 h-12 rounded-xl bg-red-500/15 border border-red-500/40 flex items-center justify-center mx-auto text-red-400">
              <ShieldAlert className="w-6 h-6" aria-hidden="true" />
            </div>
            <h1 className="text-xl font-bold tracking-tight text-slate-100">
              Consola de Monitoreo HITL 24/7
            </h1>
            <p className="text-xs text-slate-400">
              Inicia sesión para evaluar alertas de cámaras edge_client y administrar clientes
              conectados.
            </p>
          </div>

          {errorMessage ? (
            <div
              role="alert"
              className="p-3 rounded-lg bg-red-950/60 border border-red-500/50 text-xs text-red-200"
            >
              {errorMessage}
            </div>
          ) : null}

          <form onSubmit={handleSubmit} className="space-y-4">
            <div className="space-y-1.5">
              <label htmlFor="operator-email" className="block text-xs font-medium text-slate-300">
                Correo del operador
              </label>
              <div className="relative">
                <Mail
                  className="w-4 h-4 text-slate-500 absolute left-3 top-2.5 pointer-events-none"
                  aria-hidden="true"
                />
                <input
                  id="operator-email"
                  type="email"
                  required
                  autoComplete="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="admin@reccam.local"
                  className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded-lg pl-9 pr-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 outline-none"
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="operator-password"
                className="block text-xs font-medium text-slate-300"
              >
                Contraseña
              </label>
              <div className="relative">
                <Lock
                  className="w-4 h-4 text-slate-500 absolute left-3 top-2.5 pointer-events-none"
                  aria-hidden="true"
                />
                <input
                  id="operator-password"
                  type={showPassword ? "text" : "password"}
                  required
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="••••••••••••"
                  className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded-lg pl-9 pr-10 py-2 text-sm text-slate-100 placeholder:text-slate-500 outline-none"
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((prev) => !prev)}
                  aria-label={showPassword ? "Ocultar contraseña" : "Mostrar contraseña"}
                  className="absolute right-2.5 top-2 p-0.5 text-slate-400 hover:text-slate-200"
                >
                  {showPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                </button>
              </div>
            </div>

            <button
              type="submit"
              disabled={submitting}
              className="w-full py-2.5 px-4 rounded-lg bg-red-600 hover:bg-red-500 disabled:bg-slate-800 disabled:text-slate-500 text-white font-semibold text-sm transition-colors cursor-pointer"
            >
              {submitting ? "Autenticando..." : "Iniciar Sesión en Consola"}
            </button>
          </form>

          {isDevBuild ? (
            <div className="pt-3 border-t border-slate-800 flex items-center justify-between gap-2">
              <span className="text-[11px] font-mono text-slate-500">Entorno de desarrollo</span>
              <button
                type="button"
                onClick={fillDemoCredentials}
                className="text-[11px] font-mono px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-amber-300 transition-colors cursor-pointer"
              >
                Autocompletar credenciales demo
              </button>
            </div>
          ) : null}
        </div>
      </main>

      <footer className="text-center text-[11px] font-mono text-slate-500">
        Rec-Cam Security Operations • Comunicación autenticada vía JWT + WSS
      </footer>
    </div>
  );
}
