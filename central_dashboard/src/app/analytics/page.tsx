"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Activity, AlertTriangle, CheckCircle2, Clock, RefreshCw } from "lucide-react";
import { AppHeader } from "@/components/AppHeader";
import { useAlertAudio } from "@/hooks/useAlertAudio";
import { useOperatorSession } from "@/hooks/useOperatorSession";
import { useOperatorSocket } from "@/hooks/useOperatorSocket";
import { getEventDetail, listClients, listEvents } from "@/lib/api";
import { formatVerdictLabel } from "@/lib/formatters";
import {
  isPendingEventStatus,
  type ClientItem,
  type EventDetail,
  type EventSummary,
} from "@/lib/types";

export default function AnalyticsPage() {
  const { operator, ready, handleLogout } = useOperatorSession();
  const { muted, toggleMute } = useAlertAudio();

  const [events, setEvents] = useState<EventSummary[]>([]);
  const [clients, setClients] = useState<ClientItem[]>([]);
  const [resolvedDetails, setResolvedDetails] = useState<EventDetail[]>([]);
  const [selectedClientId, setSelectedClientId] = useState<string>("ALL");
  const [loading, setLoading] = useState<boolean>(true);

  const fetchAnalyticsData = useCallback(async () => {
    const [eventsRes, clientsRes] = await Promise.all([
      listEvents({ limit: 200 }),
      listClients(),
    ]);
    const resolved = eventsRes.items.filter((e) => e.status === "RESOLVED").slice(0, 25);
    const details = await Promise.all(
      resolved.map((ev) => getEventDetail(ev.id).catch(() => null))
    );
    return {
      events: eventsRes.items,
      clients: clientsRes,
      details: details.filter((d): d is EventDetail => d !== null),
    };
  }, []);

  const refreshAnalytics = useCallback(async () => {
    setLoading(true);
    try {
      const data = await fetchAnalyticsData();
      setEvents(data.events);
      setClients(data.clients);
      setResolvedDetails(data.details);
    } finally {
      setLoading(false);
    }
  }, [fetchAnalyticsData]);

  useEffect(() => {
    if (!ready) return;
    let cancelled = false;
    void fetchAnalyticsData()
      .then((data) => {
        if (cancelled) return;
        setEvents(data.events);
        setClients(data.clients);
        setResolvedDetails(data.details);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [ready, fetchAnalyticsData]);

  const { status: wsStatus, latencyMs } = useOperatorSocket({
    enabled: ready,
    onMessage: (msg) => {
      if (msg.type === "EVENT_CREATED" || msg.type === "EVENT_VERDICT_UPDATED") {
        void fetchAnalyticsData().then((data) => {
          setEvents(data.events);
          setClients(data.clients);
          setResolvedDetails(data.details);
        });
      }
    },
    onAuthError: handleLogout,
  });

  const scopedEvents = useMemo(() => {
    if (selectedClientId === "ALL") return events;
    return events.filter((e) => e.client_id === selectedClientId);
  }, [events, selectedClientId]);

  const scopedDetails = useMemo(() => {
    if (selectedClientId === "ALL") return resolvedDetails;
    return resolvedDetails.filter((d) => d.client_id === selectedClientId);
  }, [resolvedDetails, selectedClientId]);

  const stats = useMemo(() => {
    const total = scopedEvents.length;
    const pending = scopedEvents.filter((e) => isPendingEventStatus(e.status)).length;
    const resolved = scopedEvents.filter((e) => !isPendingEventStatus(e.status)).length;

    const verdictCounts = {
      FALSE_POSITIVE: 0,
      TRANSIT_BENIGN: 0,
      TRUSTED_PERSON: 0,
      CONFIRMED_THREAT: 0,
    };

    let responseSum = 0;
    let responseCount = 0;

    for (const detail of scopedDetails) {
      const latestVerdict = detail.verdicts[detail.verdicts.length - 1];
      if (!latestVerdict) continue;
      if (latestVerdict.verdict in verdictCounts) {
        verdictCounts[latestVerdict.verdict as keyof typeof verdictCounts] += 1;
      }
      if (typeof latestVerdict.response_time_ms === "number") {
        responseSum += latestVerdict.response_time_ms;
        responseCount += 1;
      }
    }

    const totalVerdicts = Object.values(verdictCounts).reduce((acc, n) => acc + n, 0);
    const falsePositivePct =
      totalVerdicts > 0
        ? Math.round(
            ((verdictCounts.FALSE_POSITIVE + verdictCounts.TRANSIT_BENIGN) / totalVerdicts) * 100
          )
        : 0;
    const avgResponseSec =
      responseCount > 0 ? (responseSum / responseCount / 1000).toFixed(1) : "0.0";

    return {
      total,
      pending,
      resolved,
      verdictCounts,
      totalVerdicts,
      falsePositivePct,
      avgResponseSec,
    };
  }, [scopedEvents, scopedDetails]);

  const perClientBreakdown = useMemo(() => {
    return clients.map((client) => {
      const clientEvents = events.filter((e) => e.client_id === client.id);
      const pending = clientEvents.filter((e) => isPendingEventStatus(e.status)).length;
      const critical = clientEvents.filter((e) => e.priority === "CRITICAL").length;
      const avgYolo =
        clientEvents.length > 0
          ? Math.round(
              (clientEvents.reduce((acc, e) => acc + e.yolo_confidence, 0) / clientEvents.length) *
                100
            )
          : 0;
      return {
        client,
        total: clientEvents.length,
        pending,
        critical,
        avgYolo,
      };
    });
  }, [clients, events]);

  if (!ready) {
    return (
      <main className="min-h-screen bg-[#090d16] flex items-center justify-center text-xs font-mono text-slate-400">
        Verificando sesión de operador...
      </main>
    );
  }

  return (
    <div className="min-h-screen flex flex-col bg-[#090d16]">
      <AppHeader
        operator={operator}
        wsStatus={wsStatus}
        latencyMs={latencyMs}
        pendingCount={events.filter((e) => isPendingEventStatus(e.status)).length}
        muted={muted}
        onToggleMute={toggleMute}
        onLogout={handleLogout}
      />

      <main className="flex-1 p-4 sm:p-6 max-w-[1500px] w-full mx-auto space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <p className="text-[10px] font-mono uppercase tracking-wider text-slate-400">
              Precisión Comercial & SLA Operativo
            </p>
            <h1 className="text-lg font-bold text-slate-100">
              Métricas HITL y Filtrado YOLO11n
            </h1>
          </div>

          <div className="flex items-center gap-2">
            <select
              aria-label="Filtrar métricas por cliente"
              value={selectedClientId}
              onChange={(e) => setSelectedClientId(e.target.value)}
              className="bg-[#111827] border border-slate-700 rounded-lg px-3 py-1.5 text-xs text-slate-200 outline-none"
            >
              <option value="ALL">Todos los clientes ({clients.length})</option>
              {clients.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </select>
            <button
              type="button"
              onClick={() => void refreshAnalytics()}
              className="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs font-mono text-slate-200 flex items-center gap-1.5 cursor-pointer"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
              <span>Actualizar</span>
            </button>
          </div>
        </div>

        <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          <div className="rounded-xl bg-[#111827] border border-slate-800 p-4 space-y-1">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>Eventos Recibidos</span>
              <Activity className="w-4 h-4 text-sky-400" aria-hidden="true" />
            </div>
            <p className="text-2xl font-bold font-mono text-slate-100">{stats.total}</p>
            <p className="text-[11px] font-mono text-slate-400">
              {stats.pending} pendientes • {stats.resolved} cerrados
            </p>
          </div>

          <div className="rounded-xl bg-[#111827] border border-slate-800 p-4 space-y-1">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>Descarte No-Amenaza</span>
              <CheckCircle2 className="w-4 h-4 text-amber-400" aria-hidden="true" />
            </div>
            <p className="text-2xl font-bold font-mono text-amber-300">{stats.falsePositivePct}%</p>
            <p className="text-[11px] font-mono text-slate-400">
              Falsos positivos + tránsito exterior
            </p>
          </div>

          <div className="rounded-xl bg-[#111827] border border-red-500/30 p-4 space-y-1">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>Amenazas Confirmadas</span>
              <AlertTriangle className="w-4 h-4 text-red-400" aria-hidden="true" />
            </div>
            <p className="text-2xl font-bold font-mono text-red-400">
              {stats.verdictCounts.CONFIRMED_THREAT}
            </p>
            <p className="text-[11px] font-mono text-slate-400">
              De {stats.totalVerdicts} veredictos auditados
            </p>
          </div>

          <div className="rounded-xl bg-[#111827] border border-emerald-500/30 p-4 space-y-1">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>Tiempo Promedio HITL</span>
              <Clock className="w-4 h-4 text-emerald-400" aria-hidden="true" />
            </div>
            <p className="text-2xl font-bold font-mono text-emerald-300">
              {stats.avgResponseSec}s
            </p>
            <p className="text-[11px] font-mono text-slate-400">Objetivo operativo &lt; 15.0s</p>
          </div>
        </section>

        <section className="grid grid-cols-1 lg:grid-cols-12 gap-4">
          <div className="lg:col-span-5 rounded-xl bg-[#111827] border border-slate-800 p-4 space-y-4">
            <h2 className="text-xs font-mono font-bold uppercase text-slate-200">
              Distribución de Veredictos HITL
            </h2>
            <div className="space-y-3">
              {(
                [
                  { key: "FALSE_POSITIVE", bar: "bg-slate-400" },
                  { key: "TRANSIT_BENIGN", bar: "bg-sky-400" },
                  { key: "TRUSTED_PERSON", bar: "bg-emerald-400" },
                  { key: "CONFIRMED_THREAT", bar: "bg-red-500" },
                ] as const
              ).map(({ key, bar }) => {
                const count = stats.verdictCounts[key];
                const pct =
                  stats.totalVerdicts > 0 ? Math.round((count / stats.totalVerdicts) * 100) : 0;
                return (
                  <div key={key} className="space-y-1">
                    <div className="flex items-center justify-between text-xs">
                      <span className="text-slate-200">{formatVerdictLabel(key)}</span>
                      <span className="font-mono text-slate-400">
                        {count} ({pct}%)
                      </span>
                    </div>
                    <div className="h-2 rounded-full bg-slate-800 overflow-hidden">
                      <div className={`h-full ${bar}`} style={{ width: `${pct}%` }} />
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          <div className="lg:col-span-7 rounded-xl bg-[#111827] border border-slate-800 p-4 space-y-3 overflow-x-auto">
            <h2 className="text-xs font-mono font-bold uppercase text-slate-200">
              Actividad por Cliente Conectado
            </h2>
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-[11px] font-mono text-slate-400 uppercase">
                <tr>
                  <th className="py-2 pr-3">Cliente</th>
                  <th className="py-2 pr-3">Código</th>
                  <th className="py-2 pr-3">Eventos</th>
                  <th className="py-2 pr-3">Pendientes</th>
                  <th className="py-2 pr-3">Críticos</th>
                  <th className="py-2">Conf. YOLO Prom.</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {perClientBreakdown.map((row) => (
                  <tr key={row.client.id}>
                    <td className="py-2 pr-3 font-medium text-slate-100">{row.client.name}</td>
                    <td className="py-2 pr-3 font-mono text-amber-300">{row.client.code}</td>
                    <td className="py-2 pr-3 font-mono text-slate-200">{row.total}</td>
                    <td className="py-2 pr-3 font-mono text-amber-300">{row.pending}</td>
                    <td className="py-2 pr-3 font-mono text-red-400">{row.critical}</td>
                    <td className="py-2 font-mono text-emerald-300">{row.avgYolo}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </main>
    </div>
  );
}
