"use client";

import { useCallback, useRef, useSyncExternalStore } from "react";
import { isSafeEventId } from "@/lib/types";

const MUTE_STORAGE_KEY = "reccam_audio_muted";
const muteSubscribers = new Set<() => void>();
const permSubscribers = new Set<() => void>();

function subscribeMute(callback: () => void) {
  muteSubscribers.add(callback);
  const onStorage = (e: StorageEvent) => {
    if (e.key === MUTE_STORAGE_KEY) {
      callback();
    }
  };
  window.addEventListener("storage", onStorage);
  return () => {
    muteSubscribers.delete(callback);
    window.removeEventListener("storage", onStorage);
  };
}

function getMuteSnapshot(): boolean {
  try {
    return window.localStorage.getItem(MUTE_STORAGE_KEY) === "true";
  } catch {
    return false;
  }
}

function getServerMuteSnapshot(): boolean {
  return false;
}

function subscribePerm(callback: () => void) {
  permSubscribers.add(callback);
  return () => {
    permSubscribers.delete(callback);
  };
}

function getPermSnapshot(): NotificationPermission {
  if (typeof window !== "undefined" && "Notification" in window) {
    return window.Notification.permission;
  }
  return "default";
}

function getServerPermSnapshot(): NotificationPermission {
  return "default";
}

export function useAlertAudio() {
  const muted = useSyncExternalStore(subscribeMute, getMuteSnapshot, getServerMuteSnapshot);
  const notificationPermission = useSyncExternalStore(
    subscribePerm,
    getPermSnapshot,
    getServerPermSnapshot
  );
  const audioCtxRef = useRef<AudioContext | null>(null);

  const toggleMute = useCallback(() => {
    const next = !getMuteSnapshot();
    try {
      window.localStorage.setItem(MUTE_STORAGE_KEY, String(next));
    } catch {
      // Ignore storage error
    }
    muteSubscribers.forEach((cb) => cb());
  }, []);

  const requestNotificationPermission = useCallback(async () => {
    if (typeof window === "undefined" || !("Notification" in window)) return;
    try {
      await window.Notification.requestPermission();
      permSubscribers.forEach((cb) => cb());
    } catch {
      // Ignore permission prompt error
    }
  }, []);

  const playAlertTone = useCallback(
    (severity: "critical" | "warning") => {
      if (muted || typeof window === "undefined") return;
      try {
        const AudioCtx =
          window.AudioContext ||
          (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
        if (!AudioCtx) return;

        if (!audioCtxRef.current) {
          audioCtxRef.current = new AudioCtx();
        }
        const ctx = audioCtxRef.current;
        if (ctx.state === "suspended") {
          void ctx.resume();
        }

        const now = ctx.currentTime;
        const pulses = severity === "critical" ? [880, 660, 880] : [540];
        pulses.forEach((freq, idx) => {
          const osc = ctx.createOscillator();
          const gain = ctx.createGain();
          osc.type = severity === "critical" ? "triangle" : "sine";
          osc.frequency.setValueAtTime(freq, now + idx * 0.16);
          gain.gain.setValueAtTime(0.001, now + idx * 0.16);
          gain.gain.exponentialRampToValueAtTime(0.12, now + idx * 0.16 + 0.02);
          gain.gain.exponentialRampToValueAtTime(0.001, now + idx * 0.16 + 0.14);
          osc.connect(gain);
          gain.connect(ctx.destination);
          osc.start(now + idx * 0.16);
          osc.stop(now + idx * 0.16 + 0.15);
        });
      } catch {
        // Browsers block audio before user gesture; ignore gracefully
      }
    },
    [muted]
  );

  const notifyBackground = useCallback(
    (
      title: string,
      body: string,
      options?: { eventId?: string; onClickEvent?: (eventId: string) => void }
    ) => {
      if (
        typeof window === "undefined" ||
        !("Notification" in window) ||
        window.Notification.permission !== "granted"
      ) {
        return;
      }
      if (document.visibilityState === "visible") return;
      const eventId = isSafeEventId(options?.eventId) ? options.eventId : undefined;
      const tag = eventId ? `reccam-alert-${eventId}` : "reccam-alert";
      const notifOptions: NotificationOptions = {
        body,
        icon: "/icon-192.svg",
        tag,
        data: { eventId: eventId ?? null },
      };
      try {
        const notification = new window.Notification(title, notifOptions);
        notification.onclick = (e) => {
          e.preventDefault();
          window.focus();
          notification.close();
          if (eventId && options?.onClickEvent) {
            options.onClickEvent(eventId);
          }
        };
      } catch {
        // Fallback for mobile PWA browsers that require ServiceWorkerRegistration.showNotification
        if ("serviceWorker" in navigator) {
          void navigator.serviceWorker.ready
            .then((reg) => reg.showNotification(title, notifOptions))
            .catch(() => undefined);
        }
      }
    },
    []
  );

  return {
    muted,
    toggleMute,
    notificationPermission,
    requestNotificationPermission,
    playAlertTone,
    notifyBackground,
  };
}
