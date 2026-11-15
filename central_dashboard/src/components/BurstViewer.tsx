"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  Camera,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Pause,
  Play,
  Radio,
  ShieldAlert,
  Video,
} from "lucide-react";
import { fetchAuthenticatedImageBlobUrl } from "@/lib/api";
import { formatOutcomeLabel, formatUtcTime, getPriorityStyle } from "@/lib/formatters";
import { isEventSeriesActive, type EventDetail, type QueueFilterTab } from "@/lib/types";

interface BurstViewerProps {
  event: EventDetail | null;
  loading: boolean;
  statusTab: QueueFilterTab;
  pendingCount: number;
  onOpenLiveStream: () => void;
  onSelectTab?: (tab: QueueFilterTab) => void;
}

export function BurstViewer({
  event,
  loading,
  statusTab,
  pendingCount,
  onOpenLiveStream,
  onSelectTab,
}: BurstViewerProps) {
  const [seqState, setSeqState] = useState<{ eventId: string; seq: number } | null>(null);
  const [playState, setPlayState] = useState<{ eventId: string; playing: boolean } | null>(null);
  const [frameUrls, setFrameUrls] = useState<Record<string, string>>({});
  const [naturalSizeState, setNaturalSizeState] = useState<{
    key: string;
    w: number;
    h: number;
  } | null>(null);

  const blobCacheRef = useRef<Map<string, string>>(new Map());
  const fetchAbortRef = useRef<AbortController | null>(null);
  const inFlightKeysRef = useRef<Set<string>>(new Set());

  const frames = useMemo(() => event?.frames ?? [], [event?.frames]);
  const framesRef = useRef(frames);
  useEffect(() => {
    framesRef.current = frames;
  }, [frames]);

  const eventId = event?.id ?? null;
  const hasMultipleFrames = frames.length > 1;

  const isPlaying =
    eventId && playState?.eventId === eventId ? playState.playing : hasMultipleFrames;

  useEffect(() => {
    if (!eventId || !isPlaying || !hasMultipleFrames) return;
    const timer = setInterval(() => {
      const list = framesRef.current;
      if (list.length <= 1) return;
      setSeqState((prev) => {
        const currentSeq = prev?.eventId === eventId ? prev.seq : list[0].sequence_number;
        const idx = list.findIndex((f) => f.sequence_number === currentSeq);
        const nextSeq =
          idx === -1 || idx === list.length - 1
            ? list[0].sequence_number
            : list[idx + 1].sequence_number;
        return { eventId, seq: nextSeq };
      });
    }, 1000);
    return () => clearInterval(timer);
  }, [eventId, isPlaying, hasMultipleFrames]);

  useEffect(() => {
    const controller = new AbortController();
    fetchAbortRef.current = controller;
    const inFlight = inFlightKeysRef.current;
    inFlight.clear();
    return () => {
      controller.abort();
      inFlight.clear();
    };
  }, [eventId]);

  useEffect(() => {
    // Evict Blob URLs from previous events (or when cleared) so 24/7 operation stays bounded in memory
    for (const [key, url] of blobCacheRef.current.entries()) {
      if (!eventId || !key.startsWith(`${eventId}:`)) {
        URL.revokeObjectURL(url);
        blobCacheRef.current.delete(key);
      }
    }

    const controller = fetchAbortRef.current;
    if (!eventId || !controller || controller.signal.aborted || frames.length === 0) return;

    const loadMissingFrames = async () => {
      for (const frame of frames) {
        if (controller.signal.aborted) break;
        const cacheKey = `${eventId}:${frame.sequence_number}`;
        if (blobCacheRef.current.has(cacheKey) || inFlightKeysRef.current.has(cacheKey)) {
          continue;
        }
        inFlightKeysRef.current.add(cacheKey);
        try {
          const url = await fetchAuthenticatedImageBlobUrl(frame.frame_url, controller.signal);
          if (!url) continue;
          if (controller.signal.aborted) {
            URL.revokeObjectURL(url);
            return;
          }
          blobCacheRef.current.set(cacheKey, url);
          setFrameUrls((prev) => {
            const next: Record<string, string> = {};
            for (const [k, v] of Object.entries(prev)) {
              if (k.startsWith(`${eventId}:`)) {
                next[k] = v;
              }
            }
            next[cacheKey] = url;
            return next;
          });
        } catch {
          // Ignore aborted or transient frame fetch failures
        } finally {
          inFlightKeysRef.current.delete(cacheKey);
        }
      }
    };

    void loadMissingFrames();
  }, [eventId, frames]);

  useEffect(() => {
    const cache = blobCacheRef.current;
    return () => {
      for (const url of cache.values()) {
        URL.revokeObjectURL(url);
      }
      cache.clear();
    };
  }, []);

  if (!event) {
    if (!loading && statusTab === "PENDING" && pendingCount === 0) {
      return (
        <main className="flex-1 flex flex-col items-center justify-center bg-[#0f131c] p-6 text-center">
          <div className="max-w-md w-full rounded-xl bg-[#111827] border border-emerald-500/35 p-6 shadow-xl flex flex-col items-center space-y-4">
            <div className="w-14 h-14 rounded-full bg-emerald-500/15 border border-emerald-500/40 flex items-center justify-center">
              <CheckCircle2 className="w-8 h-8 text-emerald-400" aria-hidden="true" />
            </div>
            <div className="space-y-1.5">
              <span className="inline-block px-2.5 py-0.5 rounded-full bg-emerald-500/15 border border-emerald-500/40 text-[10px] font-mono font-bold uppercase tracking-wider text-emerald-300">
                Cola al día
              </span>
              <h2 className="text-lg font-bold text-slate-100">
                ¡Felicidades! No tienes nada más por revisar
              </h2>
              <p className="text-xs text-slate-400 leading-relaxed">
                Todas las alertas enviadas por los edge_client han sido evaluadas. La consola
                permanece en escucha activa para nuevas detecciones.
              </p>
            </div>
            {onSelectTab ? (
              <div className="flex flex-wrap items-center justify-center gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => onSelectTab("THREATS")}
                  className="px-3 py-1.5 rounded bg-amber-500/15 hover:bg-amber-500/25 border border-amber-500/40 text-xs font-mono font-semibold text-amber-200 transition-colors cursor-pointer"
                >
                  Ver Amenazas
                </button>
                <button
                  type="button"
                  onClick={() => onSelectTab("ALL")}
                  className="px-3 py-1.5 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs font-mono text-slate-200 transition-colors cursor-pointer"
                >
                  Ver Todos
                </button>
              </div>
            ) : null}
          </div>
        </main>
      );
    }

    return (
      <main className="flex-1 flex flex-col items-center justify-center bg-[#0f131c] p-6 text-center">
        <Camera className="w-12 h-12 text-slate-600 mb-3" aria-hidden="true" />
        <h2 className="text-sm font-semibold text-slate-200 mb-1">
          {loading ? "Cargando evento seleccionado..." : "Selecciona una alerta en la cola"}
        </h2>
        <p className="text-xs text-slate-400 max-w-md">
          Aquí verás la ráfaga progresiva (15 frames base y extensión continua mientras siga
          presente un humano) enviada por el edge_client, además de la conexión en vivo a la cámara.
        </p>
      </main>
    );
  }

  const requestedSeq =
    seqState?.eventId === event.id ? seqState.seq : (frames[0]?.sequence_number ?? 1);
  const currentFrame =
    frames.find((f) => f.sequence_number === requestedSeq) ?? frames[frames.length - 1] ?? null;
  const activeSeq = currentFrame?.sequence_number ?? 1;
  const activeKey = currentFrame ? `${event.id}:${currentFrame.sequence_number}` : null;
  const activeImgUrl = activeKey ? (frameUrls[activeKey] ?? null) : null;
  const naturalSize =
    activeKey && naturalSizeState?.key === activeKey ? naturalSizeState : null;
  const pStyle = getPriorityStyle(event.priority);

  const bboxStyle = (() => {
    const rawBox =
      currentFrame?.face_bbox_json && currentFrame.face_bbox_json.length === 4
        ? currentFrame.face_bbox_json
        : event.initial_bbox && event.initial_bbox.length === 4
          ? event.initial_bbox
          : null;
    if (!rawBox || !naturalSize || naturalSize.w <= 0 || naturalSize.h <= 0) return null;
    const [x1, y1, x2, y2] = rawBox.map(Number);
    if (![x1, y1, x2, y2].every(Number.isFinite)) return null;
    const left = Math.max(0, Math.min(95, (x1 / naturalSize.w) * 100));
    const top = Math.max(0, Math.min(95, (y1 / naturalSize.h) * 100));
    const width = Math.max(4, Math.min(100 - left, ((x2 - x1) / naturalSize.w) * 100));
    const height = Math.max(6, Math.min(100 - top, ((y2 - y1) / naturalSize.h) * 100));
    return { left: `${left}%`, top: `${top}%`, width: `${width}%`, height: `${height}%` };
  })();

  const stepFrame = (delta: number) => {
    if (frames.length === 0) return;
    setPlayState({ eventId: event.id, playing: false });
    const idx = frames.findIndex((f) => f.sequence_number === activeSeq);
    if (idx === -1) {
      setSeqState({ eventId: event.id, seq: frames[0].sequence_number });
      return;
    }
    const nextIdx = (idx + delta + frames.length) % frames.length;
    setSeqState({ eventId: event.id, seq: frames[nextIdx].sequence_number });
  };

  const seriesActive = isEventSeriesActive(event);
  const totalSlots = Math.max(15, event.frames_received, frames.length);
  const finalFrameSeq =
    frames.find((f) => f.is_final)?.sequence_number ??
    (!seriesActive && frames.length > 0 ? frames[frames.length - 1].sequence_number : null);

  return (
    <main className="flex-1 flex flex-col bg-[#0f131c] min-w-0 h-full overflow-hidden">
      <div className="px-4 py-2.5 bg-[#121826] border-b border-slate-800 flex flex-wrap items-center justify-between gap-2 shrink-0">
        <div className="flex items-center gap-2.5 min-w-0">
          <span
            className={`px-2 py-0.5 rounded border text-[11px] font-mono font-bold ${pStyle.badgeClass}`}
          >
            {pStyle.label}
          </span>
          {seriesActive ? (
            <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded border bg-amber-500/15 border-amber-500/40 text-amber-200 text-[11px] font-mono font-semibold shrink-0">
              <span className="w-1.5 h-1.5 rounded-full bg-amber-400 animate-pulse" />
              EN CURSO • Recibiendo
            </span>
          ) : (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded border bg-emerald-500/15 border-emerald-500/40 text-emerald-200 text-[11px] font-mono font-semibold shrink-0">
              <CheckCircle2 className="w-3 h-3" aria-hidden="true" />
              SERIE COMPLETA
            </span>
          )}
          <div className="min-w-0">
            <h1 className="text-sm font-semibold text-slate-100 truncate">
              {event.client_name || "Cliente"} •{" "}
              {event.camera_label || `Canal ${event.camera_channel}`}
            </h1>
            <p className="text-[11px] font-mono text-slate-400 truncate">
              Edge: {event.device_uid || "Sin UID"} | CH-{event.camera_channel} | Detectado{" "}
              {formatUtcTime(event.detected_at)}
            </p>
          </div>
        </div>

        <button
          type="button"
          onClick={onOpenLiveStream}
          disabled={!event.device_uid}
          className="px-3.5 py-2 rounded bg-red-600 hover:bg-red-500 disabled:bg-slate-800 disabled:text-slate-500 text-white font-semibold text-xs flex items-center gap-2 shadow-lg shadow-red-950/50 border border-red-400/40 transition-colors cursor-pointer"
        >
          <span className="relative flex h-2 w-2">
            <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-white opacity-80" />
            <span className="relative inline-flex rounded-full h-2 w-2 bg-white" />
          </span>
          <Video className="w-4 h-4" aria-hidden="true" />
          <span>Conectar Cámara en Tiempo Real</span>
        </button>
      </div>

      <div
        className="flex-none h-[280px] sm:h-[340px] lg:flex-1 lg:h-auto lg:min-h-[280px] relative bg-black flex items-center justify-center overflow-hidden"
        style={{ containerType: "size" }}
      >
        {activeImgUrl ? (
          <div
            className="relative flex items-center justify-center max-w-full max-h-full"
            style={
              naturalSize
                ? {
                    aspectRatio: `${naturalSize.w} / ${naturalSize.h}`,
                    width: `min(100cqw, calc(100cqh * ${naturalSize.w} / ${naturalSize.h}))`,
                  }
                : undefined
            }
          >
            <img
              src={activeImgUrl}
              alt={`Frame ${currentFrame?.sequence_number ?? 1} de ${event.camera_label || "cámara"}`}
              onLoad={(e) => {
                const img = e.currentTarget;
                if (img.naturalWidth > 0 && img.naturalHeight > 0 && activeKey) {
                  setNaturalSizeState({
                    key: activeKey,
                    w: img.naturalWidth,
                    h: img.naturalHeight,
                  });
                }
              }}
              className="block w-full h-full object-contain select-none"
            />
            {bboxStyle ? (
              <div
                style={bboxStyle}
                className="absolute border-2 border-red-500 bg-red-500/10 pointer-events-none"
              >
                <span className="absolute -top-5 left-0 bg-red-600 text-white text-[10px] font-mono px-1.5 py-0.5 rounded whitespace-nowrap">
                  PERSONA {(event.yolo_confidence * 100).toFixed(0)}%
                </span>
              </div>
            ) : null}
          </div>
        ) : (
          <div className="flex flex-col items-center justify-center p-6 text-center space-y-2">
            <ShieldAlert className="w-10 h-10 text-amber-400" aria-hidden="true" />
            <p className="text-xs font-mono text-slate-300">
              {frames.length === 0
                ? "Evento registrado; esperando llegada de frames HD (1 FPS) desde edge_client..."
                : "Descargando frame autenticado..."}
            </p>
            <p className="text-[11px] font-mono text-slate-500">
              BBox inicial YOLO: [{event.initial_bbox.join(", ")}]
            </p>
          </div>
        )}

        <div className="absolute inset-0 pointer-events-none tactical-scanlines opacity-35" />

        <div className="absolute top-3 left-3 flex flex-wrap items-center gap-1.5 pointer-events-none">
          <span className="px-2 py-0.5 rounded bg-black/75 border border-slate-700 text-[11px] font-mono text-slate-200 flex items-center gap-1.5">
            <Radio className="w-3 h-3 text-emerald-400" aria-hidden="true" />
            {formatOutcomeLabel(event.outcome)}
          </span>
          {currentFrame ? (
            <span className="px-2 py-0.5 rounded bg-black/75 border border-slate-700 text-[11px] font-mono text-amber-300">
              FRAME {String(currentFrame.sequence_number).padStart(2, "0")} /{" "}
              {String(totalSlots).padStart(2, "0")}
            </span>
          ) : null}
          {currentFrame && (currentFrame.is_first || currentFrame.sequence_number === 1) ? (
            <span className="px-2 py-0.5 rounded bg-emerald-950/85 border border-emerald-500/40 text-[11px] font-mono text-emerald-300">
              PRIMER FRAME (INICIO)
            </span>
          ) : null}
          {currentFrame && currentFrame.is_final ? (
            <span className="px-2 py-0.5 rounded bg-emerald-900/85 border border-emerald-400/50 text-[11px] font-mono text-emerald-200">
              ÚLTIMO FRAME (FIN DE SERIE)
            </span>
          ) : null}
          {currentFrame && !currentFrame.person_present ? (
            <span className="px-2 py-0.5 rounded bg-sky-950/80 border border-sky-500/40 text-[11px] font-mono text-sky-300">
              Sin humano en este frame
            </span>
          ) : null}
        </div>
      </div>

      <div className="p-3 bg-[#111723] border-t border-slate-800 space-y-2.5 shrink-0">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => stepFrame(-1)}
              disabled={frames.length === 0}
              aria-label="Frame anterior"
              className="p-1.5 rounded bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-slate-200 transition-colors"
            >
              <ChevronLeft className="w-4 h-4" />
            </button>
            <button
              type="button"
              onClick={() => setPlayState({ eventId: event.id, playing: !isPlaying })}
              disabled={frames.length <= 1}
              aria-label={isPlaying ? "Pausar ráfaga" : "Reproducir ráfaga"}
              className="px-2.5 py-1.5 rounded bg-red-600 hover:bg-red-500 disabled:bg-slate-800 disabled:text-slate-500 text-white text-xs font-mono font-semibold flex items-center gap-1 transition-colors"
            >
              {isPlaying ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
              <span>{isPlaying ? "Pausa" : "Play 1 FPS"}</span>
            </button>
            <button
              type="button"
              onClick={() => stepFrame(1)}
              disabled={frames.length === 0}
              aria-label="Frame siguiente"
              className="p-1.5 rounded bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-slate-200 transition-colors"
            >
              <ChevronRight className="w-4 h-4" />
            </button>
          </div>

          <span className="text-[11px] font-mono text-slate-400 flex flex-wrap items-center gap-2">
            <span>
              Ráfaga recibida:{" "}
              <strong className="text-slate-100">{event.frames_received}</strong>{" "}
              {event.frames_received === 1 ? "frame" : "frames"}
            </span>
            {seriesActive ? (
              <span className="text-amber-300">• Serie activa (recibiendo)</span>
            ) : (
              <span className="text-emerald-300">
                • Serie cerrada
                {finalFrameSeq ? ` (FIN F${String(finalFrameSeq).padStart(2, "0")})` : ""}
              </span>
            )}
          </span>
        </div>

        <div className="grid grid-cols-5 sm:grid-cols-10 lg:grid-cols-15 gap-1 max-h-28 overflow-y-auto pr-0.5">
          {Array.from({ length: totalSlots }, (_, index) => {
            const seq = index + 1;
            const frame = frames.find((f) => f.sequence_number === seq);
            const isSelected = currentFrame?.sequence_number === seq;
            const isFirstMarker = Boolean(frame?.is_first || (frame && seq === 1));
            const isFinalMarker = Boolean(frame?.is_final);
            const noPersonMarker = Boolean(frame && !frame.person_present);
            return (
              <button
                key={seq}
                type="button"
                disabled={!frame}
                title={
                  !frame
                    ? `Frame ${seq} pendiente`
                    : isFinalMarker
                      ? `Frame ${seq} — Último frame de la serie (cierre)`
                      : isFirstMarker
                        ? `Frame ${seq} — Primer frame de la serie (inicio)`
                        : noPersonMarker
                          ? `Frame ${seq} — Sin humano visible`
                          : `Frame ${seq} — Humano detectado`
                }
                onClick={() => {
                  setPlayState({ eventId: event.id, playing: false });
                  setSeqState({ eventId: event.id, seq });
                }}
                aria-label={`Ver frame ${seq}${isFirstMarker ? " inicio de serie" : ""}${isFinalMarker ? " fin de serie" : ""}`}
                className={`relative h-7 rounded text-[11px] font-mono font-semibold border transition-colors ${
                  isSelected
                    ? "bg-red-600 border-red-400 text-white"
                    : frame
                      ? noPersonMarker
                        ? "bg-[#132033] border-sky-500/40 text-sky-200 hover:border-red-400"
                        : "bg-[#1a2234] border-emerald-500/40 text-emerald-300 hover:border-red-400"
                      : "bg-[#0a0e17] border-dashed border-slate-800 text-slate-600 cursor-not-allowed"
                }`}
              >
                {String(seq).padStart(2, "0")}
                {isFirstMarker && !isFinalMarker ? (
                  <span className="absolute top-0.5 right-0.5 text-[7px] leading-none font-bold text-emerald-200/90">
                    INI
                  </span>
                ) : null}
                {isFinalMarker ? (
                  <span className="absolute top-0.5 right-0.5 text-[7px] leading-none font-bold text-amber-200">
                    FIN
                  </span>
                ) : null}
              </button>
            );
          })}
        </div>
      </div>
    </main>
  );
}
