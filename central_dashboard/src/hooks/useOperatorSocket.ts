"use client";

import { useEffect, useRef, useState } from "react";
import { getStoredToken, getWsBaseUrl } from "@/lib/api";
import type { WsMessage } from "@/lib/types";

export type WsConnectionStatus = "connecting" | "connected" | "reconnecting" | "offline" | "auth_error";

interface UseOperatorSocketOptions {
  enabled: boolean;
  onMessage: (message: WsMessage) => void;
  onAuthError?: () => void;
}

export function useOperatorSocket({
  enabled,
  onMessage,
  onAuthError,
}: UseOperatorSocketOptions) {
  const [status, setStatus] = useState<WsConnectionStatus>("offline");
  const [latencyMs, setLatencyMs] = useState<number | null>(null);

  const onMessageRef = useRef(onMessage);
  const onAuthErrorRef = useRef(onAuthError);

  useEffect(() => {
    onMessageRef.current = onMessage;
  }, [onMessage]);

  useEffect(() => {
    onAuthErrorRef.current = onAuthError;
  }, [onAuthError]);

  useEffect(() => {
    if (!enabled) {
      return;
    }

    let disposed = false;
    let ws: WebSocket | null = null;
    let initialTimer: ReturnType<typeof setTimeout> | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let pingTimer: ReturnType<typeof setInterval> | null = null;
    let lastPingSentAt = 0;
    let attempt = 0;

    const cleanupTimers = () => {
      if (initialTimer) {
        clearTimeout(initialTimer);
        initialTimer = null;
      }
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      if (pingTimer) {
        clearInterval(pingTimer);
        pingTimer = null;
      }
    };

    const connect = () => {
      if (disposed) return;
      const token = getStoredToken();
      if (!token) {
        setStatus("offline");
        return;
      }

      setStatus(attempt === 0 ? "connecting" : "reconnecting");
      const url = `${getWsBaseUrl()}?token=${encodeURIComponent(token)}`;
      ws = new WebSocket(url);

      ws.onopen = () => {
        if (disposed) return;
        attempt = 0;
        setStatus("connected");
        lastPingSentAt = performance.now();
        ws?.send("ping");

        pingTimer = setInterval(() => {
          if (ws && ws.readyState === WebSocket.OPEN) {
            lastPingSentAt = performance.now();
            ws.send("ping");
          }
        }, 25000);
      };

      ws.onmessage = (event) => {
        if (disposed) return;
        try {
          const parsed = JSON.parse(String(event.data)) as WsMessage;
          if (parsed.type === "PONG") {
            if (lastPingSentAt > 0) {
              setLatencyMs(Math.max(1, Math.round(performance.now() - lastPingSentAt)));
            }
            return;
          }
          onMessageRef.current(parsed);
        } catch {
          // Ignore malformed WS frames
        }
      };

      ws.onclose = (closeEvent) => {
        cleanupTimers();
        if (disposed) return;
        if (closeEvent.code === 1008) {
          setStatus("auth_error");
          onAuthErrorRef.current?.();
          return;
        }
        setStatus("reconnecting");
        const delayMs = Math.min(15000, Math.round(1500 * Math.pow(1.6, attempt)));
        attempt += 1;
        reconnectTimer = setTimeout(connect, delayMs);
      };

      ws.onerror = () => {
        // Error triggers onclose which handles backoff reconnect
      };
    };

    // Defer connect slightly so React effect setup never calls setStatus synchronously
    initialTimer = setTimeout(connect, 0);

    return () => {
      disposed = true;
      cleanupTimers();
      if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
        ws.close(1000, "Component unmounted");
      }
    };
  }, [enabled]);

  return { status: enabled ? status : "offline", latencyMs };
}
