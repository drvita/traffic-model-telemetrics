"use client";

import { useEffect, useId, useRef, useState } from "react";
import { Loader2, Radio, RefreshCw, VideoOff, X } from "lucide-react";
import { fetchAuthenticatedImageBlobUrl, startLiveStream, stopLiveStream } from "@/lib/api";

interface LiveCameraModalProps {
  open: boolean;
  deviceUid: string | null;
  cameraChannel: number;
  cameraLabel: string;
  clientName: string;
  onClose: () => void;
}

export function LiveCameraModal({
  open,
  deviceUid,
  cameraChannel,
  cameraLabel,
  clientName,
  onClose,
}: LiveCameraModalProps) {
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const titleId = useId();

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (open && !dialog.open) {
      dialog.showModal();
    } else if (!open && dialog.open) {
      dialog.close();
    }
  }, [open]);

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      onClose={onClose}
      onClick={(e) => {
        if (e.target === dialogRef.current) {
          onClose();
        }
      }}
      className="m-auto w-[95vw] max-w-4xl rounded-xl bg-[#0b101b] text-slate-100 border border-slate-700 p-0 shadow-2xl backdrop:bg-black/80"
    >
      {open && deviceUid ? (
        <LiveCameraSession
          key={`${deviceUid}:${cameraChannel}`}
          deviceUid={deviceUid}
          cameraChannel={cameraChannel}
          cameraLabel={cameraLabel}
          clientName={clientName}
          titleId={titleId}
          onClose={onClose}
        />
      ) : null}
    </dialog>
  );
}

interface LiveCameraSessionProps {
  deviceUid: string;
  cameraChannel: number;
  cameraLabel: string;
  clientName: string;
  titleId: string;
  onClose: () => void;
}

function LiveCameraSession({
  deviceUid,
  cameraChannel,
  cameraLabel,
  clientName,
  titleId,
  onClose,
}: LiveCameraSessionProps) {
  const [statusMessage, setStatusMessage] = useState<string>(
    "Enviando comando START_LIVE al edge_client..."
  );
  const [frameBlobUrl, setFrameBlobUrl] = useState<string | null>(null);
  const [remainingSeconds, setRemainingSeconds] = useState<number>(90);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [frameCount, setFrameCount] = useState<number>(0);

  const currentUrlRef = useRef<string | null>(null);

  useEffect(() => {
    let active = true;
    const abortController = new AbortController();

    const startAndPoll = async () => {
      try {
        const res = await startLiveStream(deviceUid, cameraChannel, 90);
        if (!active) return;
        const ttl = Math.round(res.ttl_seconds || 90);
        setRemainingSeconds(ttl);
        setStatusMessage("Esperando frames en vivo desde la cámara...");
      } catch (err) {
        if (!active) return;
        setErrorText(
          err instanceof Error ? err.message : "No se pudo iniciar la transmisión en vivo."
        );
      }
    };

    void startAndPoll();

    let pollTimer: ReturnType<typeof setTimeout> | null = null;

    const pollOnce = async () => {
      if (!active || abortController.signal.aborted) return;
      try {
        const url = await fetchAuthenticatedImageBlobUrl(
          `/api/v1/devices/${encodeURIComponent(deviceUid)}/live-frame?t=${Date.now()}`,
          abortController.signal
        );
        if (url) {
          if (!active || abortController.signal.aborted) {
            URL.revokeObjectURL(url);
            return;
          }
          if (currentUrlRef.current) {
            URL.revokeObjectURL(currentUrlRef.current);
          }
          currentUrlRef.current = url;
          setFrameBlobUrl(url);
          setFrameCount((c) => c + 1);
          setStatusMessage("Transmisión en tiempo real activa");
        }
      } catch {
        // Live relay returns 404 until edge_client pushes the first live frame
      } finally {
        if (active && !abortController.signal.aborted) {
          pollTimer = setTimeout(() => {
            void pollOnce();
          }, 800);
        }
      }
    };

    pollTimer = setTimeout(() => {
      void pollOnce();
    }, 800);

    const countdownTimer = setInterval(() => {
      setRemainingSeconds((prev) => (prev > 0 ? prev - 1 : 0));
    }, 1000);

    return () => {
      active = false;
      abortController.abort();
      if (pollTimer) {
        clearTimeout(pollTimer);
      }
      clearInterval(countdownTimer);
      if (currentUrlRef.current) {
        URL.revokeObjectURL(currentUrlRef.current);
        currentUrlRef.current = null;
      }
      void stopLiveStream(deviceUid).catch(() => undefined);
    };
  }, [deviceUid, cameraChannel]);

  return (
    <>
      <div className="px-4 py-3 bg-[#111827] border-b border-slate-800 flex items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className="inline-flex h-2.5 w-2.5 rounded-full bg-red-500 animate-pulse" />
            <h2 id={titleId} className="text-sm font-semibold text-slate-100 truncate">
              Cámara en Tiempo Real • {clientName}
            </h2>
          </div>
          <p className="text-[11px] font-mono text-slate-400 truncate">
            {cameraLabel} (Canal {cameraChannel}) • Edge: {deviceUid}
          </p>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <span className="px-2 py-1 rounded bg-slate-900 border border-slate-700 text-[11px] font-mono text-amber-300">
            TTL {remainingSeconds}s
          </span>
          <button
            type="button"
            onClick={onClose}
            aria-label="Cerrar conexión en vivo"
            className="p-1.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 hover:text-white transition-colors"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      </div>

      <div className="relative bg-black min-h-[340px] max-h-[68vh] aspect-video w-full flex items-center justify-center overflow-hidden">
        {frameBlobUrl ? (
          <img
            src={frameBlobUrl}
            alt={`Stream en vivo ${cameraLabel}`}
            className="w-full h-full object-contain"
          />
        ) : (
          <div className="p-6 text-center space-y-3">
            {errorText ? (
              <>
                <VideoOff className="w-10 h-10 text-red-400 mx-auto" aria-hidden="true" />
                <p className="text-sm text-red-300 font-medium">{errorText}</p>
              </>
            ) : (
              <>
                <Loader2
                  className="w-8 h-8 text-red-400 animate-spin mx-auto"
                  aria-hidden="true"
                />
                <p className="text-xs font-mono text-slate-300">{statusMessage}</p>
                <p className="text-[11px] text-slate-500 max-w-md mx-auto">
                  El servidor central ha encolado START_LIVE. Cuando el edge_client responda su
                  polling de comandos comenzará a enviar cuadros JPEG en vivo.
                </p>
              </>
            )}
          </div>
        )}

        <div className="absolute top-3 left-3 flex items-center gap-2">
          <span className="px-2 py-0.5 rounded bg-black/75 border border-slate-700 text-[11px] font-mono text-emerald-300 flex items-center gap-1.5">
            <Radio className="w-3 h-3" aria-hidden="true" />
            {frameCount > 0 ? `LIVE RELAY (${frameCount} frames)` : "ENLAZANDO..."}
          </span>
        </div>
      </div>

      <div className="px-4 py-3 bg-[#111827] border-t border-slate-800 flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs font-mono text-slate-400 flex items-center gap-1.5">
          <RefreshCw className="w-3.5 h-3.5 text-slate-500" aria-hidden="true" />
          {statusMessage}
        </span>
        <button
          type="button"
          onClick={onClose}
          className="px-3 py-1.5 rounded bg-slate-800 hover:bg-red-900/60 border border-slate-700 hover:border-red-500/50 text-xs font-semibold text-slate-200 transition-colors"
        >
          Desconectar Cámara
        </button>
      </div>
    </>
  );
}
