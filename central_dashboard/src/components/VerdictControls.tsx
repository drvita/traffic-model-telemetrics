"use client";

import { useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Footprints,
  Radio,
  ShieldCheck,
  Slash,
} from "lucide-react";
import { formatOutcomeLabel, formatUtcTime, formatVerdictLabel } from "@/lib/formatters";
import { isEventSeriesActive, type EventDetail, type QueueFilterTab, type VerdictType } from "@/lib/types";

interface VerdictControlsProps {
  event: EventDetail | null;
  submitting: boolean;
  errorMessage: string | null;
  statusTab: QueueFilterTab;
  pendingCount: number;
  onSubmitVerdict: (verdict: VerdictType, notes: string) => Promise<void>;
}

const VERDICT_BUTTONS: Array<{
  verdict: VerdictType;
  hotkey: string;
  title: string;
  subtitle: string;
  icon: typeof Slash;
  className: string;
}> = [
  {
    verdict: "FALSE_POSITIVE",
    hotkey: "1",
    title: "Falso Positivo",
    subtitle: "No había humano / sombra",
    icon: Slash,
    className:
      "bg-[#161c2b] hover:bg-[#1f283c] border-slate-700 text-slate-100",
  },
  {
    verdict: "TRANSIT_BENIGN",
    hotkey: "2",
    title: "Tránsito / Calle",
    subtitle: "Paso exterior sin riesgo",
    icon: Footprints,
    className:
      "bg-sky-950/35 hover:bg-sky-900/45 border-sky-700/50 text-sky-100",
  },
  {
    verdict: "TRUSTED_PERSON",
    hotkey: "3",
    title: "Persona de Confianza",
    subtitle: "Residente o personal autorizado",
    icon: ShieldCheck,
    className:
      "bg-emerald-950/35 hover:bg-emerald-900/45 border-emerald-700/50 text-emerald-100",
  },
  {
    verdict: "CONFIRMED_THREAT",
    hotkey: "4",
    title: "Confirmar Amenaza / Alarma",
    subtitle: "Intrusión real — escalar alerta",
    icon: AlertTriangle,
    className:
      "bg-red-600/90 hover:bg-red-500 border-red-400 text-white shadow-lg shadow-red-950/60",
  },
];

export function VerdictControls({
  event,
  submitting,
  errorMessage,
  statusTab,
  pendingCount,
  onSubmitVerdict,
}: VerdictControlsProps) {
  const [noteDraft, setNoteDraft] = useState<{ eventId: string | null; text: string }>({
    eventId: null,
    text: "",
  });
  const currentEventId = event?.id ?? null;
  const notes = noteDraft.eventId === currentEventId ? noteDraft.text : "";

  useEffect(() => {
    if (!event || submitting) return;
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const matched = VERDICT_BUTTONS.find((btn) => btn.hotkey === e.key);
      if (matched) {
        e.preventDefault();
        void onSubmitVerdict(matched.verdict, notes);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [event, submitting, notes, onSubmitVerdict]);

  if (!event) {
    const emptyText =
      statusTab === "PENDING" && pendingCount === 0
        ? "¡Felicidades! Cola de pendientes en cero."
        : "Sin evento seleccionado para triage HITL.";
    return (
      <aside className="w-full lg:w-80 xl:w-96 shrink-0 bg-[#0a0e17] border-l border-slate-800 p-4 flex items-center justify-center text-xs font-mono text-center text-slate-400">
        {emptyText}
      </aside>
    );
  }

  const seriesActive = isEventSeriesActive(event);

  return (
    <aside
      aria-label="Evaluación HITL de evento"
      className="w-full lg:w-80 xl:w-96 shrink-0 bg-[#0a0e17] border-l border-slate-800 flex flex-col h-full overflow-y-auto custom-scrollbar"
    >
      <div className="px-4 py-3 border-b border-slate-800 bg-[#0f1420] flex items-center justify-between">
        <h2 className="text-xs font-mono font-bold uppercase tracking-wider text-slate-200">
          Evaluación HITL
        </h2>
        <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-slate-800 text-amber-300 border border-slate-700">
          Atajos [1..4]
        </span>
      </div>

      <div className="p-4 space-y-4">
        <div className="rounded-lg bg-[#121826] border border-slate-800 p-3 space-y-2 text-xs">
          <div className="flex items-center justify-between pb-2 border-b border-slate-800 font-mono">
            <span className="text-slate-400">Evento</span>
            <span className="text-red-300 font-semibold">{event.id.slice(0, 8)}</span>
          </div>
          <div className="grid grid-cols-2 gap-2 text-[11px]">
            <div>
              <span className="text-slate-400 block">Cliente</span>
              <span className="text-slate-100 font-medium truncate block">
                {event.client_name || "N/D"}
              </span>
            </div>
            <div>
              <span className="text-slate-400 block">Edge Client</span>
              <span className="text-slate-100 font-mono truncate block">
                {event.device_uid || "N/D"}
              </span>
            </div>
            <div>
              <span className="text-slate-400 block">Estado</span>
              <span className="text-emerald-300 font-mono">{event.status}</span>
            </div>
            <div>
              <span className="text-slate-400 block">Diagnóstico IA</span>
              <span className="text-amber-300 font-medium">
                {formatOutcomeLabel(event.outcome)}
              </span>
            </div>
          </div>
          {event.threat_tags && event.threat_tags.length > 0 ? (
            <div className="flex flex-wrap gap-1 pt-1">
              {event.threat_tags.map((tag) => (
                <span
                  key={tag}
                  className="px-1.5 py-0.5 rounded bg-red-500/20 border border-red-500/40 text-[10px] font-mono text-red-200"
                >
                  {tag}
                </span>
              ))}
            </div>
          ) : null}
        </div>

        <div
          className={`rounded-lg border p-3 space-y-1 text-xs ${
            seriesActive
              ? "bg-amber-500/10 border-amber-500/35 text-amber-100"
              : "bg-emerald-500/10 border-emerald-500/35 text-emerald-100"
          }`}
        >
          <div className="flex items-center justify-between gap-2 font-mono font-semibold text-[11px]">
            <span className="flex items-center gap-1.5">
              {seriesActive ? (
                <>
                  <Radio className="w-3.5 h-3.5 text-amber-400 animate-pulse" aria-hidden="true" />
                  <span>Estado de la Serie: EN CURSO</span>
                </>
              ) : (
                <>
                  <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400" aria-hidden="true" />
                  <span>Estado de la Serie: SERIE COMPLETA</span>
                </>
              )}
            </span>
            <span className="text-[10px] opacity-90">{event.frames_received} fr</span>
          </div>
          <p className="text-[11px] leading-relaxed text-slate-300">
            {seriesActive
              ? `El edge_client sigue enviando imágenes (${event.frames_received} recibidas). Esperará al menos 15 frames o hasta 3 seguidos sin humano. Puedes aguardar el cierre o emitir tu veredicto ahora.`
              : `Secuencia cerrada${event.closed_at ? ` (${formatUtcTime(event.closed_at)})` : ""}. Todos los frames de esta serie están listos para tu evaluación definitiva.`}
          </p>
        </div>

        <div className="space-y-1.5">
          <label
            htmlFor="hitl-notes"
            className="block text-[11px] font-mono uppercase text-slate-400"
          >
            Notas de bitácora (opcional)
          </label>
          <textarea
            id="hitl-notes"
            rows={2}
            value={notes}
            onChange={(e) => setNoteDraft({ eventId: currentEventId, text: e.target.value })}
            placeholder="Ej. Persona ingresando por portón lateral con linterna..."
            className="w-full bg-[#111724] border border-slate-700 focus:border-red-500 rounded p-2 text-xs text-slate-100 placeholder:text-slate-500 outline-none resize-none"
          />
        </div>

        {errorMessage ? (
          <div
            role="alert"
            className="p-2.5 rounded bg-red-950/60 border border-red-500/50 text-xs text-red-200"
          >
            {errorMessage}
          </div>
        ) : null}

        <div className="space-y-2">
          <p className="text-[11px] font-mono uppercase text-slate-400">
            ¿Representa una alarma real?
          </p>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-1 gap-2">
            {VERDICT_BUTTONS.map((btn) => {
              const Icon = btn.icon;
              return (
                <button
                  key={btn.verdict}
                  type="button"
                  disabled={submitting}
                  onClick={() => void onSubmitVerdict(btn.verdict, notes)}
                  className={`w-full p-2.5 rounded-lg border text-left flex items-center justify-between gap-2 transition-colors disabled:opacity-50 cursor-pointer ${btn.className}`}
                >
                  <div className="flex items-center gap-2.5 min-w-0">
                    <span className="w-6 h-6 rounded bg-black/40 border border-white/15 flex items-center justify-center font-mono text-xs font-bold shrink-0">
                      {btn.hotkey}
                    </span>
                    <div className="min-w-0">
                      <span className="block text-xs font-semibold truncate">{btn.title}</span>
                      <span className="block text-[10px] opacity-80 truncate">{btn.subtitle}</span>
                    </div>
                  </div>
                  <Icon className="w-4 h-4 shrink-0" aria-hidden="true" />
                </button>
              );
            })}
          </div>
        </div>

        {event.verdicts.length > 0 ? (
          <div className="pt-2 border-t border-slate-800 space-y-2">
            <h3 className="text-[11px] font-mono uppercase text-slate-400">
              Historial de Veredictos ({event.verdicts.length})
            </h3>
            <ul className="space-y-1.5">
              {event.verdicts.map((v) => (
                <li
                  key={v.id}
                  className="p-2 rounded bg-[#121826] border border-slate-800 text-[11px] space-y-0.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-emerald-300 flex items-center gap-1">
                      <CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" />
                      {formatVerdictLabel(v.verdict)}
                    </span>
                    <span className="font-mono text-[10px] text-slate-400">
                      {formatUtcTime(v.created_at)}
                    </span>
                  </div>
                  {v.notes ? <p className="text-slate-300">{v.notes}</p> : null}
                  {v.response_time_ms !== null ? (
                    <span className="text-[10px] font-mono text-slate-500">
                      Respuesta: {(v.response_time_ms / 1000).toFixed(1)}s
                    </span>
                  ) : null}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </div>
    </aside>
  );
}
