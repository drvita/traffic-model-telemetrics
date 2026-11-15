export type EventStatus =
  | "RECEIVING_FRAMES"
  | "PENDING_REVIEW"
  | "RESOLVED"
  | "AUTO_IGNORED_TRUSTED";

export type EventPriority = "CRITICAL" | "HIGH" | "MEDIUM" | "LOW" | "IGNORED";

export type EventOutcome =
  | "PENDING"
  | "IDENTIFIED_TRUSTED"
  | "IDENTIFIED_INTRUDER"
  | "UNKNOWN_FACE"
  | "NO_FACE_15S"
  | "EXITED_NO_FACE";

export type VerdictType =
  | "FALSE_POSITIVE"
  | "TRANSIT_BENIGN"
  | "TRUSTED_PERSON"
  | "CONFIRMED_THREAT";

export interface Operator {
  id: string;
  email: string;
  full_name: string;
  role: string;
  is_active: boolean;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  operator: Operator;
}

export interface EventFrame {
  id: string;
  sequence_number: number;
  frame_url: string;
  captured_at: string;
  person_present: boolean;
  is_first?: boolean;
  is_final: boolean;
  face_detected: boolean | null;
  face_bbox_json: number[] | null;
  liveness_score: number | null;
}

export interface OperatorVerdict {
  id: string;
  event_id: string;
  operator_id: string;
  verdict: VerdictType | string;
  response_time_ms: number | null;
  notes: string | null;
  created_at: string;
}

export interface EventSummary {
  id: string;
  client_event_uuid: string;
  client_id: string;
  client_name: string | null;
  edge_device_id: string;
  device_uid: string | null;
  camera_channel: number;
  camera_label: string | null;
  status: EventStatus | string;
  outcome: EventOutcome | string;
  priority: EventPriority | string;
  yolo_confidence: number;
  frames_received: number;
  person_still_present: boolean;
  matched_identity_id: string | null;
  face_similarity: number | null;
  threat_tags: string[] | null;
  latest_verdict?: VerdictType | string | null;
  detected_at: string;
  received_at: string;
  closed_at: string | null;
}

export interface EventDetail extends EventSummary {
  initial_bbox: number[];
  frames: EventFrame[];
  verdicts: OperatorVerdict[];
}

export interface EventListResponse {
  total: number;
  items: EventSummary[];
}

export interface ClientItem {
  id: string;
  code: string;
  name: string;
  address: string | null;
  contact_phone: string | null;
  timezone: string;
  is_active: boolean;
  created_at: string;
}

export interface ClientCreatePayload {
  code: string;
  name: string;
  address?: string | null;
  contact_phone?: string | null;
  timezone?: string;
}

export interface EdgeDevice {
  id: string;
  client_id: string;
  device_uid: string;
  hostname_lan: string | null;
  firmware_version: string | null;
  status: "ONLINE" | "OFFLINE" | string;
  last_heartbeat_at: string | null;
  created_at: string;
}

export interface EdgeDeviceCreated extends EdgeDevice {
  api_key: string;
}

export interface EdgeDeviceCreatePayload {
  device_uid: string;
  hostname_lan?: string | null;
  firmware_version?: string | null;
}

export interface CameraItem {
  id: string;
  client_id: string;
  edge_device_id: string;
  channel_number: number;
  name: string;
  zone_label: string | null;
  is_active: boolean;
}

export interface CameraCreatePayload {
  edge_device_id: string;
  channel_number: number;
  name: string;
  zone_label?: string | null;
}

export interface LiveCommandResponse {
  action: string | null;
  camera_channel: number | null;
  ttl_seconds: number | null;
}

export type WsMessage =
  | { type: "PONG" }
  | {
      type: "EVENT_CREATED";
      payload: {
        event_id: string;
        client_id: string;
        client_name: string | null;
        camera_channel: number;
        camera_label: string | null;
        status: string;
        priority: string;
        detected_at: string;
      };
    }
  | {
      type: "EVENT_FRAME_RECEIVED";
      payload: {
        event_id: string;
        sequence_number: number;
        frames_received?: number;
        frame_url: string;
        person_present: boolean;
        is_first?: boolean;
        is_final?: boolean;
        status?: string;
        closed_at?: string | null;
        face_match: string | null;
      };
    }
  | {
      type: "EVENT_AI_DECISION";
      payload: {
        event_id: string;
        outcome: string;
        priority: string;
        status?: string;
        is_final?: boolean;
        matched_identity_id: string | null;
        threat_tags: string[];
      };
    }
  | {
      type: "EVENT_VERDICT_UPDATED";
      payload: {
        event_id: string;
        verdict: VerdictType | string;
        operator_id: string;
        status: string;
        priority?: string;
        response_time_ms: number | null;
      };
    }
  | {
      type: "LIVE_STREAM_READY";
      payload: {
        device_uid: string;
        client_id: string;
        camera_channel: number;
        ttl_seconds: number;
        frame_url: string;
      };
    }
  | {
      type: "LIVE_STREAM_CLOSED";
      payload: {
        device_uid: string;
        client_id: string;
      };
    };

export type QueueFilterTab = "PENDING" | "THREATS" | "ALL";

export function isSafeEventId(value: unknown): value is string {
  return typeof value === "string" && /^[a-zA-Z0-9_-]+$/.test(value);
}

export function isPendingEventStatus(status: string): boolean {
  return status === "RECEIVING_FRAMES" || status === "PENDING_REVIEW";
}

export function isEventSeriesActive(
  event: Pick<EventSummary, "status" | "closed_at">
): boolean {
  return event.status === "RECEIVING_FRAMES" && !event.closed_at;
}

export function isThreatEvent(ev: EventSummary): boolean {
  if (ev.latest_verdict) {
    return ev.latest_verdict === "CONFIRMED_THREAT";
  }
  return ev.outcome === "IDENTIFIED_INTRUDER" || ev.priority === "CRITICAL";
}

export function matchesQueueFilter(
  ev: EventSummary,
  statusTab: QueueFilterTab,
  selectedClientId: string,
  searchQuery: string
): boolean {
  if (statusTab === "PENDING" && !isPendingEventStatus(ev.status)) return false;
  if (statusTab === "THREATS" && !isThreatEvent(ev)) return false;
  if (selectedClientId !== "ALL" && ev.client_id !== selectedClientId) return false;

  const query = searchQuery.trim().toLowerCase();
  if (!query) return true;
  const haystack = [
    ev.client_name || "",
    ev.camera_label || "",
    `canal ${ev.camera_channel}`,
    ev.device_uid || "",
    ev.id,
  ]
    .join(" ")
    .toLowerCase();
  return haystack.includes(query);
}
