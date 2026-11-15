"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AppHeader } from "@/components/AppHeader";
import { BurstViewer } from "@/components/BurstViewer";
import { EventQueue } from "@/components/EventQueue";
import { LiveCameraModal } from "@/components/LiveCameraModal";
import { VerdictControls } from "@/components/VerdictControls";
import { useAlertAudio } from "@/hooks/useAlertAudio";
import { useOperatorSession } from "@/hooks/useOperatorSession";
import { useOperatorSocket } from "@/hooks/useOperatorSocket";
import { getEventDetail, listClients, listEvents, submitEventVerdict } from "@/lib/api";
import { compareQueueEvents } from "@/lib/formatters";
import {
  isPendingEventStatus,
  isSafeEventId,
  matchesQueueFilter,
  type ClientItem,
  type EventDetail,
  type EventSummary,
  type QueueFilterTab,
  type VerdictType,
  type WsMessage,
} from "@/lib/types";

function mergeEventSummarySnapshot(
  current: EventSummary,
  incoming: EventSummary
): EventSummary {
  const keepCurrentStatus =
    current.status !== "RECEIVING_FRAMES" && incoming.status === "RECEIVING_FRAMES";
  const keepCurrentOutcome =
    current.outcome !== "PENDING" && incoming.outcome === "PENDING";
  return {
    ...incoming,
    frames_received: Math.max(current.frames_received, incoming.frames_received),
    status: keepCurrentStatus ? current.status : incoming.status,
    closed_at: current.closed_at ?? incoming.closed_at,
    outcome: keepCurrentOutcome ? current.outcome : incoming.outcome,
    priority: keepCurrentOutcome ? current.priority : incoming.priority,
    matched_identity_id: incoming.matched_identity_id ?? current.matched_identity_id,
    threat_tags:
      incoming.threat_tags && incoming.threat_tags.length > 0
        ? incoming.threat_tags
        : current.threat_tags,
    person_still_present:
      current.frames_received > incoming.frames_received
        ? current.person_still_present
        : incoming.person_still_present,
  };
}

function mergeEventDetailSnapshot(
  current: EventDetail | null,
  incoming: EventDetail
): EventDetail {
  if (!current || current.id !== incoming.id) {
    return incoming;
  }
  const mergedMap = new Map(current.frames.map((frame) => [frame.sequence_number, frame]));
  for (const frame of incoming.frames) {
    mergedMap.set(frame.sequence_number, frame);
  }
  const mergedFrames = Array.from(mergedMap.values()).sort(
    (a, b) => a.sequence_number - b.sequence_number
  );
  const summaryMerged = mergeEventSummarySnapshot(current, incoming);
  return {
    ...incoming,
    ...summaryMerged,
    frames_received: Math.max(
      current.frames_received,
      incoming.frames_received,
      mergedFrames.length
    ),
    frames: mergedFrames,
  };
}

export default function MonitorPage() {
  const { operator, ready, handleLogout } = useOperatorSession();
  const {
    muted,
    toggleMute,
    notificationPermission,
    requestNotificationPermission,
    playAlertTone,
    notifyBackground,
  } = useAlertAudio();

  const [events, setEvents] = useState<EventSummary[]>([]);
  const [clients, setClients] = useState<ClientItem[]>([]);
  const [selectedEventId, setSelectedEventId] = useState<string | null>(null);
  const [detailState, setDetailState] = useState<EventDetail | null>(null);
  const [detailErrorState, setDetailErrorState] = useState<{
    eventId: string;
    message: string;
  } | null>(null);
  const [loadingList, setLoadingList] = useState<boolean>(true);
  const [submittingVerdict, setSubmittingVerdict] = useState<boolean>(false);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [verdictErrorState, setVerdictErrorState] = useState<{
    eventId: string;
    message: string;
  } | null>(null);
  const [statusTab, setStatusTab] = useState<QueueFilterTab>("PENDING");
  const [selectedClientId, setSelectedClientId] = useState<string>("ALL");
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [mobilePanel, setMobilePanel] = useState<"queue" | "viewer">("viewer");
  const [liveModalOpen, setLiveModalOpen] = useState<boolean>(false);

  const filteredEvents = useMemo(
    () =>
      events
        .filter((ev) => matchesQueueFilter(ev, statusTab, selectedClientId, searchQuery))
        .sort(compareQueueEvents),
    [events, statusTab, selectedClientId, searchQuery]
  );

  const effectiveSelectedEventId = useMemo(() => {
    if (selectedEventId && filteredEvents.some((ev) => ev.id === selectedEventId)) {
      return selectedEventId;
    }
    return filteredEvents[0]?.id ?? null;
  }, [filteredEvents, selectedEventId]);

  const selectedEventIdRef = useRef<string | null>(null);
  const selectedAtRef = useRef<number | null>(null);
  const eventsRef = useRef<EventSummary[]>([]);

  useEffect(() => {
    selectedEventIdRef.current = effectiveSelectedEventId;
    selectedAtRef.current = Date.now();
  }, [effectiveSelectedEventId]);

  useEffect(() => {
    eventsRef.current = events;
  }, [events]);

  const openEventFromNotification = useCallback((eventId: string) => {
    if (!isSafeEventId(eventId)) return;
    if (typeof window !== "undefined") {
      window.focus();
    }
    setSelectedClientId("ALL");
    setSearchQuery("");
    setMobilePanel("viewer");
    const existing = eventsRef.current.find((ev) => ev.id === eventId);
    if (existing) {
      setStatusTab(isPendingEventStatus(existing.status) ? "PENDING" : "ALL");
      setSelectedEventId(existing.id);
      return;
    }
    setSelectedEventId(eventId);
    void getEventDetail(eventId)
      .then((detail) => {
        setEvents((prev) => (prev.some((e) => e.id === detail.id) ? prev : [detail, ...prev]));
        setDetailState(detail);
        setStatusTab(isPendingEventStatus(detail.status) ? "PENDING" : "ALL");
        setSelectedEventId(detail.id);
      })
      .catch(() => undefined);
  }, []);

  const applyInitialSnapshot = useCallback(
    (eventsItems: EventSummary[], clientsItems: ClientItem[]) => {
      setEvents(eventsItems);
      setClients(clientsItems);

      const requestedEventId =
        typeof window !== "undefined"
          ? new URLSearchParams(window.location.search).get("eventId")
          : null;
      if (isSafeEventId(requestedEventId)) {
        const matched = eventsItems.find((e) => e.id === requestedEventId);
        if (matched) {
          if (!isPendingEventStatus(matched.status)) {
            setStatusTab("ALL");
          }
          setSelectedEventId(matched.id);
          setMobilePanel("viewer");
          return;
        }
        openEventFromNotification(requestedEventId);
        return;
      }

      const initialPending = eventsItems
        .filter((ev) => isPendingEventStatus(ev.status))
        .sort(compareQueueEvents);
      if (initialPending.length > 0) {
        setSelectedEventId((prev) =>
          prev && initialPending.some((e) => e.id === prev) ? prev : initialPending[0].id
        );
      }
    },
    [openEventFromNotification]
  );

  const handleRetryInitialLoad = useCallback(async () => {
    setLoadingList(true);
    setErrorBanner(null);
    try {
      const [eventsRes, clientsRes] = await Promise.all([
        listEvents({ limit: 200 }),
        listClients(),
      ]);
      applyInitialSnapshot(eventsRes.items, clientsRes);
    } catch (err) {
      setErrorBanner(
        err instanceof Error ? err.message : "Error cargando eventos desde central_server."
      );
    } finally {
      setLoadingList(false);
    }
  }, [applyInitialSnapshot]);

  useEffect(() => {
    if (!ready) return;
    let cancelled = false;
    void Promise.all([listEvents({ limit: 200 }), listClients()])
      .then(([eventsRes, clientsRes]) => {
        if (cancelled) return;
        setErrorBanner(null);
        applyInitialSnapshot(eventsRes.items, clientsRes);
      })
      .catch((err) => {
        if (!cancelled) {
          setErrorBanner(
            err instanceof Error ? err.message : "Error cargando eventos desde central_server."
          );
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingList(false);
      });
    return () => {
      cancelled = true;
    };
  }, [ready, applyInitialSnapshot]);

  useEffect(() => {
    if (!ready || typeof window === "undefined" || !("serviceWorker" in navigator)) {
      return;
    }
    const onSwMessage = (event: MessageEvent) => {
      if (event.origin && event.origin !== window.location.origin) {
        return;
      }
      const data = event.data as { type?: unknown; eventId?: unknown } | null;
      if (data && data.type === "RECCAM_OPEN_EVENT" && isSafeEventId(data.eventId)) {
        openEventFromNotification(data.eventId);
      }
    };
    navigator.serviceWorker.addEventListener("message", onSwMessage);
    return () => navigator.serviceWorker.removeEventListener("message", onSwMessage);
  }, [ready, openEventFromNotification]);

  useEffect(() => {
    if (!ready || !effectiveSelectedEventId) {
      return;
    }
    let cancelled = false;

    void getEventDetail(effectiveSelectedEventId)
      .then((detail) => {
        if (!cancelled) {
          setDetailState(detail);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setDetailErrorState({
            eventId: effectiveSelectedEventId,
            message: err instanceof Error ? err.message : "No se pudo cargar detalle.",
          });
        }
      });

    return () => {
      cancelled = true;
    };
  }, [ready, effectiveSelectedEventId]);

  const activeDetail =
    effectiveSelectedEventId && detailState?.id === effectiveSelectedEventId ? detailState : null;
  const activeDetailError =
    effectiveSelectedEventId && detailErrorState?.eventId === effectiveSelectedEventId
      ? detailErrorState.message
      : null;
  const activeVerdictError =
    effectiveSelectedEventId && verdictErrorState?.eventId === effectiveSelectedEventId
      ? verdictErrorState.message
      : null;
  const loadingDetail = Boolean(
    ready && effectiveSelectedEventId && !activeDetail && !activeDetailError
  );

  const handleWsMessage = useCallback(
    (msg: WsMessage) => {
      if (msg.type === "EVENT_CREATED") {
        const p = msg.payload;
        const placeholder: EventSummary = {
          id: p.event_id,
          client_event_uuid: p.event_id,
          client_id: p.client_id,
          client_name: p.client_name,
          edge_device_id: "",
          device_uid: null,
          camera_channel: p.camera_channel,
          camera_label: p.camera_label,
          status: p.status,
          outcome: "PENDING",
          priority: p.priority,
          yolo_confidence: 0.85,
          frames_received: 0,
          person_still_present: true,
          matched_identity_id: null,
          face_similarity: null,
          threat_tags: null,
          latest_verdict: null,
          detected_at: p.detected_at,
          received_at: p.detected_at,
          closed_at: null,
        };

        setEvents((prev) => {
          const exists = prev.some((e) => e.id === p.event_id);
          return exists ? prev : [placeholder, ...prev];
        });
        setSelectedEventId((prev) => prev || p.event_id);

        playAlertTone(p.priority === "CRITICAL" ? "critical" : "warning");
        notifyBackground(
          `Alerta ${p.client_name || "Cliente"}`,
          `${p.camera_label || `Canal ${p.camera_channel}`} — humano detectado`,
          { eventId: p.event_id, onClickEvent: openEventFromNotification }
        );

        void getEventDetail(p.event_id)
          .then((detail) => {
            setEvents((prev) =>
              prev.map((item) =>
                item.id === detail.id ? mergeEventSummarySnapshot(item, detail) : item
              )
            );
            if (selectedEventIdRef.current === detail.id) {
              setDetailState((prev) => mergeEventDetailSnapshot(prev, detail));
            }
          })
          .catch(() => undefined);
      } else if (msg.type === "EVENT_FRAME_RECEIVED") {
        const p = msg.payload;
        const nextFramesCount = p.frames_received ?? p.sequence_number;
        const nextStatus = p.status;
        const nextClosedAt =
          p.closed_at !== undefined
            ? p.closed_at
            : p.is_final
              ? new Date().toISOString()
              : undefined;
        setEvents((prev) =>
          prev.map((item) =>
            item.id === p.event_id
              ? {
                  ...item,
                  frames_received: Math.max(item.frames_received, nextFramesCount),
                  person_still_present: p.person_present,
                  status: nextStatus ?? item.status,
                  closed_at: nextClosedAt !== undefined ? nextClosedAt : item.closed_at,
                }
              : item
          )
        );
        if (selectedEventIdRef.current === p.event_id) {
          setDetailState((prev) => {
            if (!prev || prev.id !== p.event_id) return prev;
            const incomingFrame = {
              id: `${p.event_id}-${p.sequence_number}`,
              sequence_number: p.sequence_number,
              frame_url: p.frame_url,
              captured_at: new Date().toISOString(),
              person_present: p.person_present,
              is_first: p.is_first ?? p.sequence_number === 1,
              is_final: Boolean(p.is_final),
              face_detected: null,
              face_bbox_json: null,
              liveness_score: null,
            };
            const alreadyHas = prev.frames.some((f) => f.sequence_number === p.sequence_number);
            const nextFrames = (
              alreadyHas
                ? prev.frames.map((f) =>
                    f.sequence_number === p.sequence_number
                      ? { ...f, is_first: incomingFrame.is_first, is_final: incomingFrame.is_final }
                      : f
                  )
                : [...prev.frames, incomingFrame]
            ).sort((a, b) => a.sequence_number - b.sequence_number);
            return {
              ...prev,
              frames_received: Math.max(prev.frames_received, nextFramesCount),
              person_still_present: p.person_present,
              status: nextStatus ?? prev.status,
              closed_at: nextClosedAt !== undefined ? nextClosedAt : prev.closed_at,
              frames: nextFrames,
            };
          });
        }
      } else if (msg.type === "EVENT_AI_DECISION") {
        const p = msg.payload;
        const resolvedNextStatus =
          p.status ??
          (p.outcome === "TRUSTED_IGNORED"
            ? "AUTO_IGNORED_TRUSTED"
            : p.is_final
              ? "PENDING_REVIEW"
              : undefined);
        const closedTimestamp = p.is_final ? new Date().toISOString() : undefined;
        setEvents((prev) =>
          prev.map((item) =>
            item.id === p.event_id
              ? {
                  ...item,
                  outcome: p.outcome,
                  priority: p.priority,
                  status:
                    isPendingEventStatus(item.status) && resolvedNextStatus
                      ? resolvedNextStatus
                      : item.status,
                  closed_at: item.closed_at ?? closedTimestamp ?? null,
                  threat_tags: p.threat_tags,
                  matched_identity_id: p.matched_identity_id,
                }
              : item
          )
        );
        if (selectedEventIdRef.current === p.event_id) {
          setDetailState((prev) =>
            prev && prev.id === p.event_id
              ? {
                  ...prev,
                  outcome: p.outcome,
                  priority: p.priority,
                  status:
                    isPendingEventStatus(prev.status) && resolvedNextStatus
                      ? resolvedNextStatus
                      : prev.status,
                  closed_at: prev.closed_at ?? closedTimestamp ?? null,
                  threat_tags: p.threat_tags,
                  matched_identity_id: p.matched_identity_id,
                }
              : prev
          );
        }
        if (p.priority === "CRITICAL") {
          playAlertTone("critical");
          notifyBackground(
            "Alerta CRÍTICA detectada",
            `Evento ${p.event_id.slice(0, 8)} — ${p.outcome}`,
            { eventId: p.event_id, onClickEvent: openEventFromNotification }
          );
        }
      } else if (msg.type === "EVENT_VERDICT_UPDATED") {
        const p = msg.payload;
        setEvents((prev) =>
          prev.map((item) =>
            item.id === p.event_id
              ? {
                  ...item,
                  status: p.status || "RESOLVED",
                  latest_verdict: p.verdict,
                  priority: p.priority || item.priority,
                }
              : item
          )
        );
        if (selectedEventIdRef.current === p.event_id) {
          void getEventDetail(p.event_id)
            .then((detail) => setDetailState(detail))
            .catch(() => undefined);
        }
      }
    },
    [playAlertTone, notifyBackground, openEventFromNotification]
  );

  const { status: wsStatus, latencyMs } = useOperatorSocket({
    enabled: ready,
    onMessage: handleWsMessage,
    onAuthError: handleLogout,
  });

  const prevWsStatusRef = useRef(wsStatus);
  useEffect(() => {
    const prevStatus = prevWsStatusRef.current;
    prevWsStatusRef.current = wsStatus;
    if (!ready || wsStatus !== "connected" || prevStatus !== "reconnecting") {
      return;
    }
    void Promise.all([listEvents({ limit: 200 }), listClients()])
      .then(([eventsRes, clientsRes]) => {
        setClients(clientsRes);
        setEvents((prev) => {
          const prevMap = new Map(prev.map((e) => [e.id, e]));
          return eventsRes.items.map((incoming) => {
            const existing = prevMap.get(incoming.id);
            return existing ? mergeEventSummarySnapshot(existing, incoming) : incoming;
          });
        });
      })
      .catch(() => undefined);
    if (effectiveSelectedEventId) {
      void getEventDetail(effectiveSelectedEventId)
        .then((detail) => {
          if (selectedEventIdRef.current !== detail.id) return;
          setDetailState((prev) => mergeEventDetailSnapshot(prev, detail));
        })
        .catch(() => undefined);
    }
  }, [ready, wsStatus, effectiveSelectedEventId]);

  const pendingCount = useMemo(
    () => events.filter((ev) => isPendingEventStatus(ev.status)).length,
    [events]
  );

  const handleSubmitVerdict = useCallback(
    async (verdict: VerdictType, notes: string) => {
      if (!activeDetail) return;
      setSubmittingVerdict(true);
      setVerdictErrorState(null);
      const elapsedMs = selectedAtRef.current
        ? Math.max(200, Date.now() - selectedAtRef.current)
        : 1000;

      try {
        const saved = await submitEventVerdict(activeDetail.id, {
          verdict,
          response_time_ms: elapsedMs,
          notes: notes.trim() || null,
        });

        const isConfirmedThreat = verdict === "CONFIRMED_THREAT";
        const updateEventItem = (ev: EventSummary): EventSummary =>
          ev.id === activeDetail.id
            ? {
                ...ev,
                status: "RESOLVED",
                latest_verdict: verdict,
                priority: isConfirmedThreat ? "CRITICAL" : ev.priority,
              }
            : ev;

        const updatedSnapshot = eventsRef.current.map(updateEventItem);
        setEvents((prev) => prev.map(updateEventItem));
        setDetailState((prev) =>
          prev && prev.id === activeDetail.id
            ? {
                ...prev,
                status: "RESOLVED",
                latest_verdict: verdict,
                priority: isConfirmedThreat ? "CRITICAL" : prev.priority,
                verdicts: [...prev.verdicts, saved],
              }
            : prev
        );

        // Advance automatically to the next visible event for rapid < 3s HITL workflow
        const nextVisible = updatedSnapshot
          .filter((ev) => matchesQueueFilter(ev, statusTab, selectedClientId, searchQuery))
          .sort(compareQueueEvents)
          .find((ev) => ev.id !== activeDetail.id);
        setSelectedEventId(nextVisible ? nextVisible.id : null);
      } catch (err) {
        setVerdictErrorState({
          eventId: activeDetail.id,
          message: err instanceof Error ? err.message : "No se pudo registrar el veredicto.",
        });
      } finally {
        setSubmittingVerdict(false);
      }
    },
    [activeDetail, statusTab, selectedClientId, searchQuery]
  );

  if (!ready) {
    return (
      <main className="min-h-screen bg-[#090d16] flex items-center justify-center text-xs font-mono text-slate-400">
        Verificando sesión de operador...
      </main>
    );
  }

  return (
    <div className="min-h-screen lg:h-screen flex flex-col bg-[#090d16] lg:overflow-hidden">
      <AppHeader
        operator={operator}
        wsStatus={wsStatus}
        latencyMs={latencyMs}
        pendingCount={pendingCount}
        muted={muted}
        onToggleMute={toggleMute}
        notificationPermission={notificationPermission}
        onRequestNotifications={requestNotificationPermission}
        onLogout={handleLogout}
      />

      {errorBanner ? (
        <div
          role="alert"
          className="px-4 py-2 bg-red-950/80 border-b border-red-500/40 text-xs text-red-200 flex items-center justify-between gap-2"
        >
          <span>{errorBanner}</span>
          <button
            type="button"
            onClick={() => void handleRetryInitialLoad()}
            className="px-2 py-0.5 rounded bg-red-600 hover:bg-red-500 text-white font-mono text-[11px]"
          >
            Reintentar
          </button>
        </div>
      ) : null}

      <div className="lg:hidden grid grid-cols-2 border-b border-slate-800 bg-[#0d121d] shrink-0">
        <button
          type="button"
          onClick={() => setMobilePanel("queue")}
          className={`py-2 text-xs font-mono font-semibold border-b-2 ${
            mobilePanel === "queue"
              ? "border-red-500 text-red-300 bg-red-500/10"
              : "border-transparent text-slate-400"
          }`}
        >
          Cola de Alertas ({pendingCount})
        </button>
        <button
          type="button"
          onClick={() => setMobilePanel("viewer")}
          className={`py-2 text-xs font-mono font-semibold border-b-2 ${
            mobilePanel === "viewer"
              ? "border-red-500 text-red-300 bg-red-500/10"
              : "border-transparent text-slate-400"
          }`}
        >
          Visor & Evaluación HITL
        </button>
      </div>

      <div className="flex-1 flex flex-col lg:flex-row overflow-hidden">
        <div
          className={`${
            mobilePanel === "queue" ? "flex" : "hidden"
          } lg:flex flex-col flex-1 lg:flex-initial overflow-hidden`}
        >
          {loadingList && events.length === 0 ? (
            <div className="w-full lg:w-80 xl:w-[340px] p-6 text-xs font-mono text-slate-400">
              Cargando alertas recientes...
            </div>
          ) : (
            <EventQueue
              events={events}
              clients={clients}
              selectedEventId={effectiveSelectedEventId}
              statusTab={statusTab}
              selectedClientId={selectedClientId}
              searchQuery={searchQuery}
              onSelectEvent={(id) => {
                setSelectedEventId(id);
                setMobilePanel("viewer");
              }}
              onStatusTabChange={setStatusTab}
              onClientChange={setSelectedClientId}
              onSearchChange={setSearchQuery}
            />
          )}
        </div>

        <div
          className={`${
            mobilePanel === "viewer" ? "flex" : "hidden"
          } lg:flex flex-1 flex-col lg:flex-row overflow-y-auto lg:overflow-hidden`}
        >
          <BurstViewer
            event={activeDetail}
            loading={loadingDetail || (loadingList && events.length === 0)}
            statusTab={statusTab}
            pendingCount={pendingCount}
            onOpenLiveStream={() => setLiveModalOpen(true)}
            onSelectTab={setStatusTab}
          />
          <VerdictControls
            event={activeDetail}
            submitting={submittingVerdict}
            errorMessage={activeVerdictError ?? activeDetailError}
            statusTab={statusTab}
            pendingCount={pendingCount}
            onSubmitVerdict={handleSubmitVerdict}
          />
        </div>
      </div>

      <LiveCameraModal
        open={liveModalOpen}
        deviceUid={activeDetail?.device_uid ?? null}
        cameraChannel={activeDetail?.camera_channel ?? 1}
        cameraLabel={
          activeDetail?.camera_label || `Canal ${activeDetail?.camera_channel ?? 1}`
        }
        clientName={activeDetail?.client_name || "Cliente"}
        onClose={() => setLiveModalOpen(false)}
      />
    </div>
  );
}
