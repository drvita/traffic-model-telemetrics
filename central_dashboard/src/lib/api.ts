import type {
  CameraCreatePayload,
  CameraItem,
  ClientCreatePayload,
  ClientItem,
  EdgeDevice,
  EdgeDeviceCreated,
  EdgeDeviceCreatePayload,
  EventDetail,
  EventListResponse,
  LiveCommandResponse,
  Operator,
  OperatorVerdict,
  TokenResponse,
  VerdictType,
} from "./types";

const TOKEN_STORAGE_KEY = "reccam_access_token";
const OPERATOR_STORAGE_KEY = "reccam_operator";

export function getApiBaseUrl(): string {
  if (typeof window !== "undefined") {
    return (
      process.env.NEXT_PUBLIC_API_URL ||
      `${window.location.protocol}//${window.location.hostname}:8000`
    );
  }
  return process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
}

export function getWsBaseUrl(): string {
  if (process.env.NEXT_PUBLIC_WS_URL) {
    return process.env.NEXT_PUBLIC_WS_URL;
  }
  const apiUrl = getApiBaseUrl();
  if (apiUrl.startsWith("https://")) {
    return `${apiUrl.replace("https://", "wss://")}/ws/operator`;
  }
  return `${apiUrl.replace("http://", "ws://")}/ws/operator`;
}

export function getStoredToken(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY);
  } catch {
    return null;
  }
}

export function getStoredOperator(): Operator | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(OPERATOR_STORAGE_KEY);
    return raw ? (JSON.parse(raw) as Operator) : null;
  } catch {
    return null;
  }
}

export function saveSession(tokenResponse: TokenResponse): void {
  if (typeof window === "undefined") return;
  window.localStorage.setItem(TOKEN_STORAGE_KEY, tokenResponse.access_token);
  window.localStorage.setItem(OPERATOR_STORAGE_KEY, JSON.stringify(tokenResponse.operator));
}

export function clearSession(): void {
  if (typeof window === "undefined") return;
  window.localStorage.removeItem(TOKEN_STORAGE_KEY);
  window.localStorage.removeItem(OPERATOR_STORAGE_KEY);
}

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function requestJson<T>(
  path: string,
  options: RequestInit = {},
  requireAuth = true
): Promise<T> {
  const headers = new Headers(options.headers);
  if (!headers.has("Content-Type") && options.body && typeof options.body === "string") {
    headers.set("Content-Type", "application/json");
  }

  if (requireAuth) {
    const token = getStoredToken();
    if (!token) {
      throw new ApiError("Sesión no iniciada.", 401);
    }
    headers.set("Authorization", `Bearer ${token}`);
  }

  const res = await fetch(`${getApiBaseUrl()}${path}`, {
    ...options,
    headers,
    cache: "no-store",
  });

  if (res.status === 401 && requireAuth) {
    clearSession();
  }

  if (!res.ok) {
    let detail = `Error HTTP ${res.status}`;
    try {
      const payload = (await res.json()) as { detail?: string | Array<{ msg?: string }> };
      if (typeof payload.detail === "string") {
        detail = payload.detail;
      } else if (Array.isArray(payload.detail) && payload.detail[0]?.msg) {
        detail = payload.detail[0].msg;
      }
    } catch {
      // keep generic error detail
    }
    throw new ApiError(detail, res.status);
  }

  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export async function loginOperator(email: string, password: string): Promise<TokenResponse> {
  const result = await requestJson<TokenResponse>(
    "/api/v1/auth/login",
    {
      method: "POST",
      body: JSON.stringify({ email, password }),
    },
    false
  );
  saveSession(result);
  return result;
}

export async function fetchCurrentOperator(): Promise<Operator> {
  return requestJson<Operator>("/api/v1/auth/me");
}

export async function checkBackendHealth(): Promise<{ status: boolean; latencyMs: number }> {
  const started = performance.now();
  try {
    const res = await fetch(`${getApiBaseUrl()}/api/health`, {
      cache: "no-store",
      signal: AbortSignal.timeout(3000),
    });
    const latencyMs = Math.round(performance.now() - started);
    const data = (await res.json().catch(() => null)) as { status?: boolean } | null;
    return { status: Boolean(res.ok && data?.status), latencyMs };
  } catch {
    return { status: false, latencyMs: Math.round(performance.now() - started) };
  }
}

export async function listEvents(params?: {
  status?: string;
  priority?: string;
  client_id?: string;
  limit?: number;
  offset?: number;
}): Promise<EventListResponse> {
  const qs = new URLSearchParams();
  if (params?.status) qs.set("status", params.status);
  if (params?.priority) qs.set("priority", params.priority);
  if (params?.client_id) qs.set("client_id", params.client_id);
  qs.set("limit", String(params?.limit ?? 200));
  if (params?.offset) qs.set("offset", String(params.offset));
  return requestJson<EventListResponse>(`/api/v1/events?${qs.toString()}`);
}

export async function getEventDetail(eventId: string): Promise<EventDetail> {
  return requestJson<EventDetail>(`/api/v1/events/${encodeURIComponent(eventId)}`);
}

export async function submitEventVerdict(
  eventId: string,
  payload: {
    verdict: VerdictType;
    response_time_ms?: number;
    notes?: string | null;
  }
): Promise<OperatorVerdict> {
  return requestJson<OperatorVerdict>(`/api/v1/events/${encodeURIComponent(eventId)}/verdict`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function fetchAuthenticatedImageBlobUrl(
  relativeOrAbsoluteUrl: string,
  signal?: AbortSignal
): Promise<string | null> {
  const token = getStoredToken();
  if (!token) return null;

  let apiBaseUrl: URL;
  let resolvedUrl: URL;
  try {
    apiBaseUrl = new URL(getApiBaseUrl());
    resolvedUrl = new URL(relativeOrAbsoluteUrl, apiBaseUrl);
  } catch {
    return null;
  }

  if (
    resolvedUrl.origin !== apiBaseUrl.origin ||
    !resolvedUrl.pathname.startsWith("/api/v1/")
  ) {
    return null;
  }

  const res = await fetch(resolvedUrl.toString(), {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
    signal,
  });

  if (res.status === 401) {
    clearSession();
    return null;
  }
  if (!res.ok) return null;

  const contentType = res.headers.get("content-type") || "";
  if (!contentType.toLowerCase().startsWith("image/")) {
    return null;
  }

  const blob = await res.blob();
  if (signal?.aborted) {
    return null;
  }
  return URL.createObjectURL(blob);
}

export async function startLiveStream(
  deviceUid: string,
  cameraChannel: number,
  ttlSeconds = 90
): Promise<LiveCommandResponse> {
  return requestJson<LiveCommandResponse>(
    `/api/v1/devices/${encodeURIComponent(deviceUid)}/live/start`,
    {
      method: "POST",
      body: JSON.stringify({ camera_channel: cameraChannel, ttl_seconds: ttlSeconds }),
    }
  );
}

export async function stopLiveStream(deviceUid: string): Promise<LiveCommandResponse> {
  return requestJson<LiveCommandResponse>(
    `/api/v1/devices/${encodeURIComponent(deviceUid)}/live/stop`,
    {
      method: "POST",
    }
  );
}

export async function listClients(): Promise<ClientItem[]> {
  return requestJson<ClientItem[]>("/api/v1/clients");
}

export async function createClient(payload: ClientCreatePayload): Promise<ClientItem> {
  return requestJson<ClientItem>("/api/v1/clients", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function listClientDevices(clientId: string): Promise<EdgeDevice[]> {
  return requestJson<EdgeDevice[]>(`/api/v1/clients/${encodeURIComponent(clientId)}/devices`);
}

export async function createClientDevice(
  clientId: string,
  payload: EdgeDeviceCreatePayload
): Promise<EdgeDeviceCreated> {
  return requestJson<EdgeDeviceCreated>(
    `/api/v1/clients/${encodeURIComponent(clientId)}/devices`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    }
  );
}

export async function listClientCameras(clientId: string): Promise<CameraItem[]> {
  return requestJson<CameraItem[]>(`/api/v1/clients/${encodeURIComponent(clientId)}/cameras`);
}

export async function createClientCamera(
  clientId: string,
  payload: CameraCreatePayload
): Promise<CameraItem> {
  return requestJson<CameraItem>(`/api/v1/clients/${encodeURIComponent(clientId)}/cameras`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
