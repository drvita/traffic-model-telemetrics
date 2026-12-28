import {
  isPendingEventStatus,
  type EventPriority,
  type EventSummary,
  type VerdictType,
} from "./types";

export function formatUtcTime(isoString: string | null | undefined): string {
  if (!isoString) return "--:--:--";
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return "--:--:--";
  return date.toLocaleTimeString("es-MX", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

export function formatRelativeAge(isoString: string | null | undefined): string {
  if (!isoString) return "Sin registro";
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return "Sin registro";
  const diffSec = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
  if (diffSec < 60) return `hace ${diffSec}s`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `hace ${diffMin}m`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `hace ${diffHr}h`;
  return `hace ${Math.floor(diffHr / 24)}d`;
}

export interface PriorityStyle {
  label: string;
  borderClass: string;
  badgeClass: string;
  dotClass: string;
}

const PRIORITY_STYLES: Record<string, PriorityStyle> = {
  CRITICAL: {
    label: "CRÍTICO",
    borderClass: "border-l-[#DC2626]",
    badgeClass: "bg-[#DC2626] text-white border-[#DC2626]",
    dotClass: "bg-[#DC2626]",
  },
  HIGH: {
    label: "ALTA",
    borderClass: "border-l-[#EA580C]",
    badgeClass: "bg-[#EA580C] text-white border-[#EA580C]",
    dotClass: "bg-[#EA580C]",
  },
  MEDIUM: {
    label: "MEDIA",
    borderClass: "border-l-[#D97706]",
    badgeClass: "bg-[#D97706] text-white border-[#D97706]",
    dotClass: "bg-[#D97706]",
  },
  LOW: {
    label: "BAJA",
    borderClass: "border-l-[#0284C7]",
    badgeClass: "bg-[#0284C7] text-white border-[#0284C7]",
    dotClass: "bg-[#0284C7]",
  },
  IGNORED: {
    label: "CONFIANZA",
    borderClass: "border-l-[#10B981]",
    badgeClass: "bg-[#131A22] text-[#10B981] border-[#10B981]",
    dotClass: "bg-[#10B981]",
  },
};

export function getPriorityStyle(priority: EventPriority | string): PriorityStyle {
  return (
    PRIORITY_STYLES[priority] || {
      label: priority || "EVENTO",
      borderClass: "border-l-slate-500",
      badgeClass: "bg-slate-700/40 text-slate-300 border-slate-600",
      dotClass: "bg-slate-400",
    }
  );
}

export function formatOutcomeLabel(outcome: string): string {
  switch (outcome) {
    case "IDENTIFIED_INTRUDER":
    case "KNOWN_INTRUDER":
      return "Intruso Conocido";
    case "IDENTIFIED_TRUSTED":
    case "TRUSTED_IGNORED":
      return "Persona de Confianza";
    case "UNKNOWN_FACE":
      return "Rostro Desconocido";
    case "NO_FACE_15S":
      return "15s Sin Rostro";
    case "EXITED_NO_FACE":
      return "Salió del Cuadro";
    case "PENDING":
      return "Evaluación Pendiente";
    default:
      return outcome;
  }
}

export function formatVerdictLabel(verdict: VerdictType | string): string {
  switch (verdict) {
    case "FALSE_POSITIVE":
      return "Falso Positivo";
    case "TRANSIT_BENIGN":
      return "Tránsito / Calle";
    case "TRUSTED_PERSON":
      return "Persona de Confianza";
    case "CONFIRMED_THREAT":
      return "Alarma Confirmada";
    default:
      return verdict;
  }
}

export function prioritySortWeight(priority: string): number {
  switch (priority) {
    case "CRITICAL":
      return 0;
    case "HIGH":
      return 1;
    case "MEDIUM":
      return 2;
    case "LOW":
      return 3;
    case "IGNORED":
      return 4;
    default:
      return 5;
  }
}

export function compareQueueEvents(a: EventSummary, b: EventSummary): number {
  const aPending = isPendingEventStatus(a.status);
  const bPending = isPendingEventStatus(b.status);
  if (aPending !== bPending) return aPending ? -1 : 1;
  const pDiff = prioritySortWeight(a.priority) - prioritySortWeight(b.priority);
  if (pDiff !== 0) return pDiff;
  return new Date(b.detected_at).getTime() - new Date(a.detected_at).getTime();
}
