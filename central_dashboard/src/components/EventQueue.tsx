"use client";

import { useMemo } from "react";
import { Camera, CheckCircle2, Clock, Search } from "lucide-react";
import {
  compareQueueEvents,
  formatOutcomeLabel,
  formatUtcTime,
  getPriorityStyle,
} from "@/lib/formatters";
import {
  isEventSeriesActive,
  isPendingEventStatus,
  isThreatEvent,
  matchesQueueFilter,
  type ClientItem,
  type EventSummary,
  type QueueFilterTab,
} from "@/lib/types";

export type { QueueFilterTab };

interface EventQueueProps {
  events: EventSummary[];
  clients: ClientItem[];
  selectedEventId: string | null;
  statusTab: QueueFilterTab;
  selectedClientId: string;
  searchQuery: string;
  onSelectEvent: (eventId: string) => void;
  onStatusTabChange: (tab: QueueFilterTab) => void;
  onClientChange: (clientId: string) => void;
  onSearchChange: (value: string) => void;
}

export function EventQueue({
  events,
  clients,
  selectedEventId,
  statusTab,
  selectedClientId,
  searchQuery,
  onSelectEvent,
  onStatusTabChange,
  onClientChange,
  onSearchChange,
}: EventQueueProps) {
  const counts = useMemo(() => {
    let pending = 0;
    let threats = 0;
    for (const ev of events) {
      if (isPendingEventStatus(ev.status)) pending += 1;
      if (isThreatEvent(ev)) threats += 1;
    }
    return { pending, threats, all: events.length };
  }, [events]);

  const clientOptions = useMemo(() => {
    const map = new Map<string, string>();
    for (const c of clients) {
      map.set(c.id, c.name);
    }
    for (const ev of events) {
      if (!map.has(ev.client_id)) {
        map.set(ev.client_id, ev.client_name || ev.client_id.slice(0, 8));
      }
    }
    return Array.from(map.entries()).map(([id, name]) => ({ id, name }));
  }, [clients, events]);

  const filteredEvents = useMemo(() => {
    return events
      .filter((ev) => matchesQueueFilter(ev, statusTab, selectedClientId, searchQuery))
      .sort(compareQueueEvents);
  }, [events, statusTab, selectedClientId, searchQuery]);

  return (
    <section
      aria-label="Cola de alertas en vivo"
      className="w-full lg:w-80 xl:w-[340px] shrink-0 bg-[#0a0e17] border-r border-slate-800 flex flex-col h-full overflow-hidden"
    >
      <div className="p-3 border-b border-slate-800 bg-[#0f1420] space-y-2.5 shrink-0">
        <div className="flex items-center justify-between">
          <h2 className="text-xs font-mono font-bold uppercase tracking-wider text-slate-200">
            Cola de Alertas Edge
          </h2>
          <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700">
            {filteredEvents.length} visibles
          </span>
        </div>

        <div className="relative">
          <Search
            className="w-3.5 h-3.5 text-slate-500 absolute left-2.5 top-2.5 pointer-events-none"
            aria-hidden="true"
          />
          <input
            type="search"
            value={searchQuery}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder="Buscar cliente, cámara o ID..."
            aria-label="Buscar eventos en cola"
            className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded pl-8 pr-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 outline-none"
          />
        </div>

        <select
          aria-label="Filtrar por cliente"
          value={selectedClientId}
          onChange={(e) => onClientChange(e.target.value)}
          className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded px-2.5 py-1.5 text-xs text-slate-200 outline-none"
        >
          <option value="ALL">Todos los clientes ({clientOptions.length})</option>
          {clientOptions.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </select>

        <div className="grid grid-cols-3 gap-1 text-[10px] font-mono">
          <button
            type="button"
            onClick={() => onStatusTabChange("PENDING")}
            className={`py-1.5 px-1 rounded border transition-colors whitespace-nowrap cursor-pointer ${
              statusTab === "PENDING"
                ? "bg-red-500/20 border-red-500/50 text-red-200 font-bold"
                : "bg-[#111827] border-slate-800 text-slate-400 hover:text-slate-200"
            }`}
          >
            Pendientes ({counts.pending})
          </button>
          <button
            type="button"
            onClick={() => onStatusTabChange("THREATS")}
            className={`py-1.5 px-1 rounded border transition-colors whitespace-nowrap cursor-pointer ${
              statusTab === "THREATS"
                ? "bg-amber-500/20 border-red-500/60 text-amber-200 font-bold"
                : "bg-[#111827] border-slate-800 text-slate-400 hover:text-amber-200"
            }`}
          >
            Amenazas ({counts.threats})
          </button>
          <button
            type="button"
            onClick={() => onStatusTabChange("ALL")}
            className={`py-1.5 px-1 rounded border transition-colors whitespace-nowrap cursor-pointer ${
              statusTab === "ALL"
                ? "bg-sky-500/15 border-sky-500/40 text-sky-300 font-bold"
                : "bg-[#111827] border-slate-800 text-slate-400 hover:text-slate-200"
            }`}
          >
            Todos ({counts.all})
          </button>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto custom-scrollbar divide-y divide-slate-800/80">
        {filteredEvents.length === 0 ? (
          statusTab === "PENDING" && counts.pending === 0 ? (
            <div className="p-6 text-center space-y-2.5">
              <div className="w-10 h-10 rounded-full bg-emerald-500/15 border border-emerald-500/40 flex items-center justify-center mx-auto">
                <CheckCircle2 className="w-5 h-5 text-emerald-400" aria-hidden="true" />
              </div>
              <p className="text-xs font-mono font-semibold text-emerald-300">
                ¡Felicidades! No tienes nada más por revisar.
              </p>
              <p className="text-[11px] text-slate-400">
                Tu cola de pendientes está al día. Las nuevas alertas de edge_client aparecerán aquí
                al instante.
              </p>
            </div>
          ) : (
            <div className="p-6 text-center space-y-2">
              <p className="text-xs font-mono text-slate-400">
                {statusTab === "THREATS"
                  ? "Sin amenazas registradas para este filtro."
                  : "No hay notificaciones para el filtro seleccionado."}
              </p>
              <p className="text-[11px] text-slate-500">
                Las nuevas detecciones enviadas por los dispositivos edge_client aparecerán aquí
                automáticamente vía WebSocket.
              </p>
            </div>
          )
        ) : (
          filteredEvents.map((ev) => {
            const pStyle = getPriorityStyle(ev.priority);
            const active = ev.id === selectedEventId;
            const seriesActive = isEventSeriesActive(ev);
            const progressPct = seriesActive
              ? ev.frames_received >= 15
                ? 100
                : Math.min(100, Math.round((ev.frames_received / 15) * 100))
              : 100;
            return (
              <button
                key={ev.id}
                type="button"
                onClick={() => onSelectEvent(ev.id)}
                className={`w-full text-left p-3 border-l-4 transition-colors ${pStyle.borderClass} ${
                  active
                    ? "bg-[#1c2333] ring-1 ring-inset ring-red-500/40"
                    : "bg-[#0b101b] hover:bg-[#141a29]"
                }`}
              >
                <div className="flex items-start justify-between gap-2 mb-1">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span
                      className={`px-1.5 py-0.5 rounded border text-[10px] font-mono font-bold shrink-0 ${pStyle.badgeClass}`}
                    >
                      {pStyle.label}
                    </span>
                    <span className="text-xs font-semibold text-slate-100 truncate">
                      {ev.client_name || "Cliente sin nombre"}
                    </span>
                  </div>
                  <span className="text-[10px] font-mono text-slate-400 flex items-center gap-1 shrink-0">
                    <Clock className="w-3 h-3" aria-hidden="true" />
                    {formatUtcTime(ev.detected_at)}
                  </span>
                </div>

                <div className="flex items-center justify-between text-[11px] text-slate-300 mb-1.5">
                  <span className="flex items-center gap-1 truncate">
                    <Camera className="w-3 h-3 text-slate-400 shrink-0" aria-hidden="true" />
                    {ev.camera_label || `Canal ${ev.camera_channel}`} (CH-{ev.camera_channel})
                  </span>
                  <span className="font-mono text-[10px] text-amber-300 shrink-0">
                    YOLO {(ev.yolo_confidence * 100).toFixed(0)}%
                  </span>
                </div>

                <div className="flex items-center justify-between gap-2 text-[10px] font-mono text-slate-400 mb-1.5">
                  <span className="truncate">{formatOutcomeLabel(ev.outcome)}</span>
                  {seriesActive ? (
                    <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-amber-500/15 border border-amber-500/40 text-amber-300 font-semibold shrink-0">
                      <span className="w-1.5 h-1.5 rounded-full bg-amber-400 animate-pulse" />
                      EN CURSO • Recibiendo
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-emerald-500/15 border border-emerald-500/35 text-emerald-300 font-semibold shrink-0">
                      SERIE COMPLETA
                    </span>
                  )}
                </div>

                <div className="flex items-center justify-between text-[10px] font-mono text-slate-400 mb-1">
                  <span>{seriesActive ? "Esperando fin de presencia" : "Secuencia cerrada"}</span>
                  <span className="text-slate-200 font-semibold">
                    {ev.frames_received} {ev.frames_received === 1 ? "frame" : "frames"}
                  </span>
                </div>

                <div className="w-full h-1.5 bg-slate-800 rounded-full overflow-hidden">
                  <div
                    className={`h-full transition-all duration-300 ${
                      seriesActive ? "bg-amber-400 animate-pulse" : "bg-emerald-500"
                    }`}
                    style={{ width: `${progressPct}%` }}
                  />
                </div>
              </button>
            );
          })
        )}
      </div>
    </section>
  );
}
