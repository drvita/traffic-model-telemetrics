"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  BarChart3,
  Bell,
  LogOut,
  Radio,
  ShieldAlert,
  Users,
  Volume2,
  VolumeX,
} from "lucide-react";
import type { WsConnectionStatus } from "@/hooks/useOperatorSocket";
import type { Operator } from "@/lib/types";

interface AppHeaderProps {
  operator: Operator | null;
  wsStatus: WsConnectionStatus;
  latencyMs: number | null;
  pendingCount: number;
  muted: boolean;
  onToggleMute: () => void;
  notificationPermission?: NotificationPermission;
  onRequestNotifications?: () => void;
  onLogout: () => void;
}

const NAV_ITEMS = [
  { href: "/monitor", label: "Consola HITL", icon: Activity },
  { href: "/clients", label: "Clientes & Edge", icon: Users },
  { href: "/analytics", label: "Métricas", icon: BarChart3 },
];

export function AppHeader({
  operator,
  wsStatus,
  latencyMs,
  pendingCount,
  muted,
  onToggleMute,
  notificationPermission,
  onRequestNotifications,
  onLogout,
}: AppHeaderProps) {
  const pathname = usePathname();

  const wsBadge = (() => {
    switch (wsStatus) {
      case "connected":
        return {
          text: "WS LIVE",
          dot: "bg-emerald-400 animate-pulse",
          box: "border-emerald-500/40 bg-emerald-950/40 text-emerald-300",
        };
      case "connecting":
      case "reconnecting":
        return {
          text: wsStatus === "connecting" ? "CONECTANDO" : "RECONECTANDO",
          dot: "bg-amber-400 animate-pulse",
          box: "border-amber-500/40 bg-amber-950/40 text-amber-300",
        };
      case "auth_error":
        return {
          text: "AUTH EXPIRADA",
          dot: "bg-red-500",
          box: "border-red-500/40 bg-red-950/40 text-red-300",
        };
      default:
        return {
          text: "WS OFFLINE",
          dot: "bg-slate-500",
          box: "border-slate-700 bg-slate-900 text-slate-400",
        };
    }
  })();

  return (
    <header className="w-full bg-[#131A22] border-b border-[#1F2937] shrink-0 z-40">
      <div className="h-12 px-3 sm:px-4 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 sm:gap-4 min-w-0 flex-1">
          <Link
            href="/monitor"
            className="flex items-center gap-1.5 sm:gap-2 font-mono font-bold text-[11px] sm:text-sm tracking-wide sm:tracking-wider text-slate-100 uppercase min-w-0"
          >
            <span className="relative flex h-2.5 w-2.5 shrink-0">
              <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-[#06B6D4] opacity-75" />
              <span className="relative inline-flex rounded-full h-2.5 w-2.5 bg-[#06B6D4]" />
            </span>
            <ShieldAlert className="w-4 h-4 text-[#06B6D4] shrink-0" aria-hidden="true" />
            <span className="truncate">SMART SURVEILLANCE</span>
          </Link>

          <nav aria-label="Navegación principal" className="hidden md:flex items-center gap-1">
            {NAV_ITEMS.map((item) => {
              const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
              const Icon = item.icon;
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={`px-3 py-1.5 rounded text-xs font-medium flex items-center gap-1.5 transition-colors ${
                    active
                      ? "bg-[#06B6D4]/15 text-[#06B6D4] border border-[#06B6D4]/50"
                      : "text-slate-400 hover:text-slate-100 hover:bg-[#1F2937]"
                  }`}
                >
                  <Icon className="w-3.5 h-3.5" aria-hidden="true" />
                  <span>{item.label}</span>
                </Link>
              );
            })}
          </nav>
        </div>

        <div className="flex items-center gap-1.5 sm:gap-3 shrink-0 whitespace-nowrap">
          <div
            className={`flex items-center gap-1 sm:gap-1.5 px-1.5 sm:px-2 py-1 rounded border text-[10px] sm:text-[11px] font-mono whitespace-nowrap ${wsBadge.box}`}
            title="Estado de conexión en tiempo real con central_server"
          >
            <span className={`h-2 w-2 rounded-full ${wsBadge.dot}`} />
            <Radio className="w-3 h-3 hidden sm:block" aria-hidden="true" />
            <span className="font-semibold">{wsBadge.text}</span>
            {latencyMs !== null && wsStatus === "connected" ? (
              <span className="text-[10px] opacity-80 hidden sm:inline">{latencyMs}ms</span>
            ) : null}
          </div>

          <div
            className={`px-2 py-1 rounded border text-[11px] font-mono font-semibold ${
              pendingCount > 0
                ? "border-red-500/40 bg-red-950/50 text-red-300"
                : "border-slate-700 bg-slate-900 text-slate-400"
            }`}
          >
            {pendingCount} <span className="hidden sm:inline">PENDIENTES</span>
          </div>

          <button
            type="button"
            onClick={onToggleMute}
            aria-label={muted ? "Activar alertas sonoras" : "Silenciar alertas sonoras"}
            title={muted ? "Activar audio de alarmas" : "Silenciar audio de alarmas"}
            className={`p-1.5 rounded border text-xs transition-colors ${
              muted
                ? "border-amber-500/40 bg-amber-950/30 text-amber-300"
                : "border-slate-700 bg-slate-900 text-slate-300 hover:text-white hover:bg-slate-800"
            }`}
          >
            {muted ? <VolumeX className="w-4 h-4" /> : <Volume2 className="w-4 h-4" />}
          </button>

          {notificationPermission === "default" && onRequestNotifications ? (
            <button
              type="button"
              onClick={onRequestNotifications}
              aria-label="Habilitar notificaciones de escritorio"
              title="Habilitar notificaciones de escritorio"
              className="hidden sm:flex p-1.5 rounded border border-slate-700 bg-slate-900 text-slate-300 hover:text-white hover:bg-slate-800 transition-colors"
            >
              <Bell className="w-4 h-4" />
            </button>
          ) : null}

          {operator ? (
            <div className="hidden lg:flex items-center gap-2 pl-2 border-l border-slate-800">
              <div className="w-6 h-6 rounded bg-slate-800 border border-slate-700 flex items-center justify-center text-[10px] font-mono font-bold text-red-300">
                {operator.full_name.slice(0, 2).toUpperCase()}
              </div>
              <div className="flex flex-col leading-tight">
                <span className="text-[11px] font-medium text-slate-200 max-w-36 truncate">
                  {operator.full_name}
                </span>
                <span className="text-[10px] font-mono text-emerald-400">{operator.email}</span>
              </div>
            </div>
          ) : null}

          <button
            type="button"
            onClick={onLogout}
            aria-label="Cerrar sesión"
            className="flex items-center gap-1 px-2.5 py-1.5 rounded border border-slate-700 bg-slate-900 hover:bg-red-950/60 hover:border-red-500/40 text-slate-300 hover:text-red-200 text-xs font-mono transition-colors"
          >
            <LogOut className="w-3.5 h-3.5" aria-hidden="true" />
            <span className="hidden sm:inline">Salir</span>
          </button>
        </div>
      </div>

      <nav
        aria-label="Navegación móvil"
        className="md:hidden grid grid-cols-3 border-t border-[#1F2937] bg-[#0B0F14]"
      >
        {NAV_ITEMS.map((item) => {
          const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
          const Icon = item.icon;
          return (
            <Link
              key={item.href}
              href={item.href}
              className={`py-2 px-2 text-[11px] font-medium flex items-center justify-center gap-1.5 border-b-2 transition-colors ${
                active
                  ? "border-[#06B6D4] text-[#06B6D4] bg-[#131A22]"
                  : "border-transparent text-slate-400 hover:text-slate-200"
              }`}
            >
              <Icon className="w-3.5 h-3.5" aria-hidden="true" />
              <span>{item.label}</span>
            </Link>
          );
        })}
      </nav>
    </header>
  );
}
