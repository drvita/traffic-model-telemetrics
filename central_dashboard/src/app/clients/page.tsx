"use client";

import { FormEvent, useEffect, useMemo, useState } from "react";
import {
  Camera,
  Check,
  Copy,
  Cpu,
  KeyRound,
  PlusCircle,
  Search,
  Server,
  ShieldAlert,
  Users,
} from "lucide-react";
import { AppHeader } from "@/components/AppHeader";
import { useAlertAudio } from "@/hooks/useAlertAudio";
import { useOperatorSession } from "@/hooks/useOperatorSession";
import { useOperatorSocket } from "@/hooks/useOperatorSocket";
import {
  createClient,
  createClientCamera,
  createClientDevice,
  getApiBaseUrl,
  listClientCameras,
  listClientDevices,
  listClients,
  listEvents,
} from "@/lib/api";
import { formatRelativeAge } from "@/lib/formatters";
import {
  isPendingEventStatus,
  type CameraItem,
  type ClientItem,
  type EdgeDevice,
  type EdgeDeviceCreated,
} from "@/lib/types";

export default function ClientsPage() {
  const { operator, ready, handleLogout } = useOperatorSession();
  const { muted, toggleMute } = useAlertAudio();

  const [clients, setClients] = useState<ClientItem[]>([]);
  const [selectedClientId, setSelectedClientId] = useState<string | null>(null);
  const [devices, setDevices] = useState<EdgeDevice[]>([]);
  const [cameras, setCameras] = useState<CameraItem[]>([]);
  const [pendingCount, setPendingCount] = useState<number>(0);
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [loading, setLoading] = useState<boolean>(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Form: New Client
  const [showNewClientForm, setShowNewClientForm] = useState<boolean>(false);
  const [clientCode, setClientCode] = useState("");
  const [clientName, setClientName] = useState("");
  const [clientAddress, setClientAddress] = useState("");
  const [clientPhone, setClientPhone] = useState("");
  const [clientTimezone, setClientTimezone] = useState("America/Mexico_City");
  const [savingClient, setSavingClient] = useState(false);

  // Form: New Edge Device
  const [deviceUid, setDeviceUid] = useState("");
  const [hostnameLan, setHostnameLan] = useState("");
  const [firmwareVersion, setFirmwareVersion] = useState("1.0.0");
  const [savingDevice, setSavingDevice] = useState(false);
  const [createdDeviceCreds, setCreatedDeviceCreds] = useState<{
    clientId: string;
    device: EdgeDeviceCreated;
  } | null>(null);
  const [copiedField, setCopiedField] = useState<"key" | "env" | null>(null);

  // Form: New Camera
  const [camEdgeId, setCamEdgeId] = useState("");
  const [camChannel, setCamChannel] = useState("1");
  const [camName, setCamName] = useState("");
  const [camZone, setCamZone] = useState("");
  const [savingCamera, setSavingCamera] = useState(false);

  const { status: wsStatus, latencyMs } = useOperatorSocket({
    enabled: ready,
    onMessage: (msg) => {
      if (msg.type === "EVENT_CREATED") {
        setPendingCount((c) => c + 1);
      } else if (msg.type === "EVENT_VERDICT_UPDATED") {
        setPendingCount((c) => Math.max(0, c - 1));
      }
    },
    onAuthError: handleLogout,
  });

  useEffect(() => {
    if (!ready) return;
    let cancelled = false;
    void Promise.all([listClients(), listEvents({ limit: 200 })])
      .then(([clientsList, eventsList]) => {
        if (cancelled) return;
        setErrorMsg(null);
        setClients(clientsList);
        setPendingCount(eventsList.items.filter((e) => isPendingEventStatus(e.status)).length);
        if (clientsList.length > 0) {
          setSelectedClientId((prev) =>
            prev && clientsList.some((c) => c.id === prev) ? prev : clientsList[0].id
          );
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setErrorMsg(err instanceof Error ? err.message : "No se pudieron cargar los clientes.");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [ready]);

  useEffect(() => {
    if (!ready || !selectedClientId) return;
    let cancelled = false;
    void Promise.all([listClientDevices(selectedClientId), listClientCameras(selectedClientId)])
      .then(([devRows, camRows]) => {
        if (cancelled) return;
        setDevices(devRows);
        setCameras(camRows);
        if (devRows.length > 0) {
          setCamEdgeId((prev) =>
            prev && devRows.some((d) => d.id === prev) ? prev : devRows[0].id
          );
        } else {
          setCamEdgeId("");
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setErrorMsg(
            err instanceof Error
              ? err.message
              : "Error cargando dispositivos y cámaras del cliente."
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, [ready, selectedClientId]);

  const filteredClients = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return clients;
    return clients.filter((c) =>
      `${c.code} ${c.name} ${c.address || ""}`.toLowerCase().includes(q)
    );
  }, [clients, searchQuery]);

  const selectedClient = useMemo(
    () => clients.find((c) => c.id === selectedClientId) ?? null,
    [clients, selectedClientId]
  );

  const handleCreateClient = async (e: FormEvent) => {
    e.preventDefault();
    setSavingClient(true);
    setErrorMsg(null);
    try {
      const created = await createClient({
        code: clientCode.trim(),
        name: clientName.trim(),
        address: clientAddress.trim() || null,
        contact_phone: clientPhone.trim() || null,
        timezone: clientTimezone,
      });
      setClients((prev) => [created, ...prev]);
      setSelectedClientId(created.id);
      setShowNewClientForm(false);
      setClientCode("");
      setClientName("");
      setClientAddress("");
      setClientPhone("");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "No se pudo crear el cliente.");
    } finally {
      setSavingClient(false);
    }
  };

  const handleCreateDevice = async (e: FormEvent) => {
    e.preventDefault();
    if (!selectedClient) return;
    setSavingDevice(true);
    setErrorMsg(null);
    try {
      const created = await createClientDevice(selectedClient.id, {
        device_uid: deviceUid.trim(),
        hostname_lan: hostnameLan.trim() || null,
        firmware_version: firmwareVersion.trim() || null,
      });
      setCreatedDeviceCreds({ clientId: selectedClient.id, device: created });
      setDevices((prev) => [...prev, created]);
      setCamEdgeId(created.id);
      setDeviceUid("");
      setHostnameLan("");
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : "No se pudo registrar el dispositivo edge_client."
      );
    } finally {
      setSavingDevice(false);
    }
  };

  const handleCreateCamera = async (e: FormEvent) => {
    e.preventDefault();
    if (!selectedClient || !camEdgeId) return;
    setSavingCamera(true);
    setErrorMsg(null);
    try {
      const created = await createClientCamera(selectedClient.id, {
        edge_device_id: camEdgeId,
        channel_number: Number(camChannel),
        name: camName.trim(),
        zone_label: camZone.trim() || null,
      });
      setCameras((prev) =>
        [...prev, created].sort((a, b) => a.channel_number - b.channel_number)
      );
      setCamChannel(String(Math.min(64, Number(camChannel) + 1)));
      setCamName("");
      setCamZone("");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "No se pudo registrar la cámara.");
    } finally {
      setSavingCamera(false);
    }
  };

  const activeCreatedCreds =
    createdDeviceCreds?.clientId === selectedClientId ? createdDeviceCreds.device : null;

  const envSnippet = activeCreatedCreds
    ? [
        `CENTRAL_API_URL=${getApiBaseUrl()}`,
        `EDGE_DEVICE_ID=${activeCreatedCreds.device_uid}`,
        `EDGE_API_KEY=${activeCreatedCreds.api_key}`,
      ].join("\n")
    : "";

  const copyText = async (text: string, type: "key" | "env") => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedField(type);
      setTimeout(() => setCopiedField(null), 2000);
    } catch {
      // Clipboard fallback ignored
    }
  };

  if (!ready) {
    return (
      <main className="min-h-screen bg-[#090d16] flex items-center justify-center text-xs font-mono text-slate-400">
        Verificando sesión de operador...
      </main>
    );
  }

  return (
    <div className="min-h-screen flex flex-col bg-[#090d16]">
      <AppHeader
        operator={operator}
        wsStatus={wsStatus}
        latencyMs={latencyMs}
        pendingCount={pendingCount}
        muted={muted}
        onToggleMute={toggleMute}
        onLogout={handleLogout}
      />

      <div className="border-b border-slate-800 bg-[#0d121d] px-4 py-3 flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="text-[10px] font-mono uppercase tracking-wider text-slate-400">
            Infraestructura & Aprovisionamiento Multi-Tenant
          </p>
          <h1 className="text-base sm:text-lg font-bold text-slate-100">
            Clientes Conectados y Permisos <span className="font-mono text-red-400">edge_client</span>
          </h1>
        </div>

        <button
          type="button"
          onClick={() => setShowNewClientForm((prev) => !prev)}
          className="px-3.5 py-2 rounded-lg bg-red-600 hover:bg-red-500 text-white text-xs font-semibold flex items-center gap-1.5 transition-colors cursor-pointer"
        >
          <PlusCircle className="w-4 h-4" aria-hidden="true" />
          <span>{showNewClientForm ? "Cerrar Formulario" : "Nuevo Cliente"}</span>
        </button>
      </div>

      {errorMsg ? (
        <div
          role="alert"
          className="mx-4 mt-3 p-3 rounded-lg bg-red-950/60 border border-red-500/50 text-xs text-red-200"
        >
          {errorMsg}
        </div>
      ) : null}

      <div className="flex-1 grid grid-cols-1 lg:grid-cols-12 gap-4 p-4 max-w-[1600px] w-full mx-auto">
        <section
          aria-label="Directorio de clientes"
          className="lg:col-span-4 space-y-3 flex flex-col"
        >
          {showNewClientForm ? (
            <form
              onSubmit={handleCreateClient}
              className="rounded-xl bg-[#111827] border border-red-500/40 p-4 space-y-3"
            >
              <h2 className="text-xs font-mono font-bold uppercase text-red-300 flex items-center gap-1.5">
                <Users className="w-4 h-4" aria-hidden="true" />
                Dar de Alta Nuevo Cliente
              </h2>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <div>
                  <label
                    htmlFor="new-client-code"
                    className="block text-[11px] font-mono text-slate-400 mb-1"
                  >
                    Código único *
                  </label>
                  <input
                    id="new-client-code"
                    required
                    minLength={2}
                    maxLength={64}
                    pattern="[-a-zA-Z0-9_]+"
                    value={clientCode}
                    onChange={(e) => setClientCode(e.target.value)}
                    placeholder="CLI-NORTE-002"
                    className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded px-2.5 py-1.5 text-xs font-mono text-slate-100 outline-none"
                  />
                </div>
                <div>
                  <label
                    htmlFor="new-client-tz"
                    className="block text-[11px] font-mono text-slate-400 mb-1"
                  >
                    Zona horaria
                  </label>
                  <select
                    id="new-client-tz"
                    value={clientTimezone}
                    onChange={(e) => setClientTimezone(e.target.value)}
                    className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded px-2 py-1.5 text-xs text-slate-100 outline-none"
                  >
                    <option value="America/Mexico_City">America/Mexico_City</option>
                    <option value="America/Monterrey">America/Monterrey</option>
                    <option value="America/Bogota">America/Bogota</option>
                    <option value="America/New_York">America/New_York</option>
                  </select>
                </div>
              </div>

              <div>
                <label
                  htmlFor="new-client-name"
                  className="block text-[11px] font-mono text-slate-400 mb-1"
                >
                  Nombre / Residencia *
                </label>
                <input
                  id="new-client-name"
                  required
                  minLength={2}
                  maxLength={200}
                  value={clientName}
                  onChange={(e) => setClientName(e.target.value)}
                  placeholder="Residencia Las Lomas #42"
                  className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded px-2.5 py-1.5 text-xs text-slate-100 outline-none"
                />
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <div>
                  <label
                    htmlFor="new-client-address"
                    className="block text-[11px] font-mono text-slate-400 mb-1"
                  >
                    Dirección
                  </label>
                  <input
                    id="new-client-address"
                    value={clientAddress}
                    onChange={(e) => setClientAddress(e.target.value)}
                    placeholder="Av. Principal 120"
                    className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded px-2.5 py-1.5 text-xs text-slate-100 outline-none"
                  />
                </div>
                <div>
                  <label
                    htmlFor="new-client-phone"
                    className="block text-[11px] font-mono text-slate-400 mb-1"
                  >
                    Teléfono de contacto
                  </label>
                  <input
                    id="new-client-phone"
                    value={clientPhone}
                    onChange={(e) => setClientPhone(e.target.value)}
                    placeholder="+52 81 0000 0000"
                    className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded px-2.5 py-1.5 text-xs font-mono text-slate-100 outline-none"
                  />
                </div>
              </div>

              <button
                type="submit"
                disabled={savingClient}
                className="w-full py-2 rounded bg-red-600 hover:bg-red-500 disabled:bg-slate-800 text-white text-xs font-semibold transition-colors cursor-pointer"
              >
                {savingClient ? "Guardando Cliente..." : "Crear Cliente"}
              </button>
            </form>
          ) : null}

          <div className="rounded-xl bg-[#0e1422] border border-slate-800 overflow-hidden flex-1 flex flex-col">
            <div className="p-3 border-b border-slate-800 bg-[#121929] space-y-2">
              <div className="flex items-center justify-between text-xs font-mono">
                <span className="font-bold text-slate-200 uppercase">Clientes ({clients.length})</span>
              </div>
              <div className="relative">
                <Search
                  className="w-3.5 h-3.5 text-slate-500 absolute left-2.5 top-2.5"
                  aria-hidden="true"
                />
                <input
                  type="search"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="Filtrar por código o nombre..."
                  className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded pl-8 pr-2.5 py-1.5 text-xs text-slate-100 outline-none"
                />
              </div>
            </div>

            <div className="divide-y divide-slate-800 max-h-[560px] overflow-y-auto custom-scrollbar">
              {loading ? (
                <p className="p-4 text-xs font-mono text-slate-400">Cargando clientes...</p>
              ) : filteredClients.length === 0 ? (
                <p className="p-4 text-xs font-mono text-slate-400">
                  No hay clientes coincidentes.
                </p>
              ) : (
                filteredClients.map((client) => {
                  const active = client.id === selectedClientId;
                  return (
                    <button
                      key={client.id}
                      type="button"
                      onClick={() => setSelectedClientId(client.id)}
                      className={`w-full text-left p-3.5 transition-colors border-l-4 ${
                        active
                          ? "bg-[#192235] border-l-red-500"
                          : "bg-[#0e1422] border-l-transparent hover:bg-[#141c2e]"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2 mb-1">
                        <span className="font-mono text-[11px] px-1.5 py-0.5 rounded bg-slate-800 border border-slate-700 text-amber-300">
                          {client.code}
                        </span>
                        <span
                          className={`text-[10px] font-mono px-1.5 py-0.5 rounded ${
                            client.is_active
                              ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                              : "bg-slate-800 text-slate-400"
                          }`}
                        >
                          {client.is_active ? "ACTIVO" : "INACTIVO"}
                        </span>
                      </div>
                      <p className="text-sm font-semibold text-slate-100">{client.name}</p>
                      <p className="text-[11px] text-slate-400 truncate mt-0.5">
                        {client.address || "Sin dirección registrada"}
                      </p>
                    </button>
                  );
                })
              )}
            </div>
          </div>
        </section>

        <section className="lg:col-span-8 space-y-4">
          {!selectedClient ? (
            <div className="rounded-xl bg-[#0e1422] border border-slate-800 p-8 text-center text-xs font-mono text-slate-400">
              Selecciona o crea un cliente para gestionar sus dispositivos edge_client y cámaras.
            </div>
          ) : (
            <>
              <div className="rounded-xl bg-[#111827] border border-slate-800 p-4 flex flex-wrap items-center justify-between gap-3">
                <div>
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-xs px-2 py-0.5 rounded bg-red-500/15 border border-red-500/30 text-red-300">
                      {selectedClient.code}
                    </span>
                    <h2 className="text-base font-bold text-slate-100">{selectedClient.name}</h2>
                  </div>
                  <p className="text-xs text-slate-400 mt-1">
                    {selectedClient.address || "Dirección no especificada"} •{" "}
                    {selectedClient.contact_phone || "Sin teléfono"} • {selectedClient.timezone}
                  </p>
                </div>
                <div className="flex items-center gap-3 text-xs font-mono">
                  <div className="px-3 py-1.5 rounded bg-[#090d16] border border-slate-800">
                    <span className="text-slate-400">Edge:</span>{" "}
                    <strong className="text-slate-100">{devices.length}</strong>
                  </div>
                  <div className="px-3 py-1.5 rounded bg-[#090d16] border border-slate-800">
                    <span className="text-slate-400">Cámaras:</span>{" "}
                    <strong className="text-slate-100">{cameras.length}</strong>
                  </div>
                </div>
              </div>

              {activeCreatedCreds ? (
                <div
                  role="status"
                  className="rounded-xl bg-amber-950/30 border border-amber-500/60 p-4 space-y-3"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-2 text-amber-300">
                      <KeyRound className="w-4 h-4 shrink-0" aria-hidden="true" />
                      <h3 className="text-xs font-mono font-bold uppercase">
                        Credenciales edge_client Generadas ({activeCreatedCreds.device_uid})
                      </h3>
                    </div>
                    <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-red-500/20 text-red-200 border border-red-500/40">
                      SE MUESTRA UNA SOLA VEZ
                    </span>
                  </div>
                  <p className="text-xs text-amber-100/90">
                    Copia esta API Key en el archivo <code className="font-mono">edge_client/.env</code>{" "}
                    del dispositivo físico. El servidor central solo almacena el hash PBKDF2 y no
                    volverá a mostrarla.
                  </p>

                  <div className="flex items-center justify-between gap-2 bg-[#090d16] border border-slate-700 rounded-lg px-3 py-2">
                    <code className="text-xs font-mono text-emerald-300 break-all">
                      {activeCreatedCreds.api_key}
                    </code>
                    <button
                      type="button"
                      onClick={() => void copyText(activeCreatedCreds.api_key, "key")}
                      className="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-xs font-mono text-slate-200 flex items-center gap-1 shrink-0"
                    >
                      {copiedField === "key" ? (
                        <Check className="w-3.5 h-3.5 text-emerald-400" />
                      ) : (
                        <Copy className="w-3.5 h-3.5" />
                      )}
                      <span>{copiedField === "key" ? "Copiado" : "Copiar Key"}</span>
                    </button>
                  </div>

                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between">
                      <span className="text-[11px] font-mono text-slate-400">
                        Bloque .env listo para edge_client:
                      </span>
                      <button
                        type="button"
                        onClick={() => void copyText(envSnippet, "env")}
                        className="px-2.5 py-1 rounded bg-amber-600 hover:bg-amber-500 text-black font-semibold text-[11px] font-mono flex items-center gap-1"
                      >
                        {copiedField === "env" ? (
                          <Check className="w-3.5 h-3.5" />
                        ) : (
                          <Copy className="w-3.5 h-3.5" />
                        )}
                        <span>{copiedField === "env" ? ".env Copiado" : "Copiar .env"}</span>
                      </button>
                    </div>
                    <pre className="p-2.5 rounded bg-[#090d16] border border-slate-800 text-[11px] font-mono text-slate-300 overflow-x-auto">
                      {envSnippet}
                    </pre>
                  </div>
                </div>
              ) : null}

              <div className="rounded-xl bg-[#0e1422] border border-slate-800 p-4 space-y-4">
                <div className="flex items-center justify-between">
                  <h3 className="text-xs font-mono font-bold uppercase text-slate-200 flex items-center gap-2">
                    <Server className="w-4 h-4 text-emerald-400" aria-hidden="true" />
                    Dispositivos edge_client Permitidos ({devices.length})
                  </h3>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  {devices.length === 0 ? (
                    <p className="text-xs text-slate-400 col-span-full">
                      Aún no hay dispositivos edge_client vinculados a este cliente.
                    </p>
                  ) : (
                    devices.map((dev) => {
                      const isOnline = dev.status === "ONLINE";
                      return (
                        <div
                          key={dev.id}
                          className="rounded-lg bg-[#131b2c] border border-slate-800 p-3 space-y-2"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-mono text-xs font-bold text-slate-100 flex items-center gap-1.5">
                              <Cpu className="w-3.5 h-3.5 text-slate-400" aria-hidden="true" />
                              {dev.device_uid}
                            </span>
                            <span
                              className={`px-2 py-0.5 rounded text-[10px] font-mono font-bold border ${
                                isOnline
                                  ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/40"
                                  : "bg-slate-800 text-slate-400 border-slate-700"
                              }`}
                            >
                              {dev.status}
                            </span>
                          </div>
                          <div className="text-[11px] font-mono text-slate-400 space-y-0.5">
                            <p>LAN/Host: {dev.hostname_lan || "No especificado"}</p>
                            <p>Heartbeat: {formatRelativeAge(dev.last_heartbeat_at)}</p>
                            <p>Firmware: {dev.firmware_version || "N/D"}</p>
                          </div>
                        </div>
                      );
                    })
                  )}
                </div>

                <form
                  onSubmit={handleCreateDevice}
                  className="pt-3 border-t border-slate-800 grid grid-cols-1 sm:grid-cols-4 gap-2.5 items-end"
                >
                  <div>
                    <label
                      htmlFor="new-device-uid"
                      className="block text-[11px] font-mono text-slate-400 mb-1"
                    >
                      Device UID *
                    </label>
                    <input
                      id="new-device-uid"
                      required
                      minLength={2}
                      maxLength={120}
                      pattern="[-a-zA-Z0-9_]+"
                      value={deviceUid}
                      onChange={(e) => setDeviceUid(e.target.value)}
                      placeholder="rpi5-cliente-002"
                      className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded px-2.5 py-1.5 text-xs font-mono text-slate-100 outline-none"
                    />
                  </div>
                  <div>
                    <label
                      htmlFor="new-device-host"
                      className="block text-[11px] font-mono text-slate-400 mb-1"
                    >
                      Hostname / IP LAN
                    </label>
                    <input
                      id="new-device-host"
                      value={hostnameLan}
                      onChange={(e) => setHostnameLan(e.target.value)}
                      placeholder="192.168.1.50"
                      className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded px-2.5 py-1.5 text-xs font-mono text-slate-100 outline-none"
                    />
                  </div>
                  <div>
                    <label
                      htmlFor="new-device-fw"
                      className="block text-[11px] font-mono text-slate-400 mb-1"
                    >
                      Versión Edge
                    </label>
                    <input
                      id="new-device-fw"
                      value={firmwareVersion}
                      onChange={(e) => setFirmwareVersion(e.target.value)}
                      placeholder="1.0.0"
                      className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded px-2.5 py-1.5 text-xs font-mono text-slate-100 outline-none"
                    />
                  </div>
                  <button
                    type="submit"
                    disabled={savingDevice}
                    className="py-1.5 px-3 rounded bg-amber-500 hover:bg-amber-400 disabled:bg-slate-800 text-black font-semibold text-xs transition-colors cursor-pointer"
                  >
                    {savingDevice ? "Generando..." : "Dar de Alta Edge + API Key"}
                  </button>
                </form>
              </div>

              <div className="rounded-xl bg-[#0e1422] border border-slate-800 p-4 space-y-4">
                <h3 className="text-xs font-mono font-bold uppercase text-slate-200 flex items-center gap-2">
                  <Camera className="w-4 h-4 text-sky-400" aria-hidden="true" />
                  Cámaras Registradas ({cameras.length})
                </h3>

                {cameras.length === 0 ? (
                  <p className="text-xs text-slate-400">
                    No hay canales registrados para este cliente.
                  </p>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-slate-800 text-[11px] font-mono text-slate-400 uppercase">
                        <tr>
                          <th className="py-2 pr-3">Canal</th>
                          <th className="py-2 pr-3">Nombre</th>
                          <th className="py-2 pr-3">Zona</th>
                          <th className="py-2 pr-3">Dispositivo Edge</th>
                          <th className="py-2">Estado</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-800/70">
                        {cameras.map((cam) => {
                          const ownerEdge = devices.find((d) => d.id === cam.edge_device_id);
                          return (
                            <tr key={cam.id}>
                              <td className="py-2 pr-3 font-mono text-amber-300">
                                CH-{cam.channel_number}
                              </td>
                              <td className="py-2 pr-3 font-medium text-slate-100">{cam.name}</td>
                              <td className="py-2 pr-3 text-slate-400">
                                {cam.zone_label || "General"}
                              </td>
                              <td className="py-2 pr-3 font-mono text-slate-300">
                                {ownerEdge?.device_uid || cam.edge_device_id.slice(0, 8)}
                              </td>
                              <td className="py-2">
                                <span className="px-1.5 py-0.5 rounded text-[10px] font-mono bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                                  {cam.is_active ? "ACTIVA" : "INACTIVA"}
                                </span>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}

                {devices.length > 0 ? (
                  <form
                    onSubmit={handleCreateCamera}
                    className="pt-3 border-t border-slate-800 grid grid-cols-1 sm:grid-cols-5 gap-2.5 items-end"
                  >
                    <div>
                      <label
                        htmlFor="cam-edge"
                        className="block text-[11px] font-mono text-slate-400 mb-1"
                      >
                        Edge Client *
                      </label>
                      <select
                        id="cam-edge"
                        value={camEdgeId}
                        onChange={(e) => setCamEdgeId(e.target.value)}
                        className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded px-2 py-1.5 text-xs font-mono text-slate-100 outline-none"
                      >
                        {devices.map((d) => (
                          <option key={d.id} value={d.id}>
                            {d.device_uid}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label
                        htmlFor="cam-channel"
                        className="block text-[11px] font-mono text-slate-400 mb-1"
                      >
                        Canal RTSP *
                      </label>
                      <input
                        id="cam-channel"
                        type="number"
                        min={1}
                        max={64}
                        required
                        value={camChannel}
                        onChange={(e) => setCamChannel(e.target.value)}
                        className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded px-2.5 py-1.5 text-xs font-mono text-slate-100 outline-none"
                      />
                    </div>
                    <div>
                      <label
                        htmlFor="cam-name"
                        className="block text-[11px] font-mono text-slate-400 mb-1"
                      >
                        Nombre de cámara *
                      </label>
                      <input
                        id="cam-name"
                        required
                        minLength={1}
                        maxLength={120}
                        value={camName}
                        onChange={(e) => setCamName(e.target.value)}
                        placeholder="Acceso Principal"
                        className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded px-2.5 py-1.5 text-xs text-slate-100 outline-none"
                      />
                    </div>
                    <div>
                      <label
                        htmlFor="cam-zone"
                        className="block text-[11px] font-mono text-slate-400 mb-1"
                      >
                        Etiqueta / Zona
                      </label>
                      <input
                        id="cam-zone"
                        value={camZone}
                        onChange={(e) => setCamZone(e.target.value)}
                        placeholder="Cochera Norte"
                        className="w-full bg-[#090d16] border border-slate-700 focus:border-red-500 rounded px-2.5 py-1.5 text-xs text-slate-100 outline-none"
                      />
                    </div>
                    <button
                      type="submit"
                      disabled={savingCamera}
                      className="py-1.5 px-3 rounded bg-sky-600 hover:bg-sky-500 disabled:bg-slate-800 text-white font-semibold text-xs transition-colors cursor-pointer"
                    >
                      {savingCamera ? "Agregando..." : "Registrar Cámara"}
                    </button>
                  </form>
                ) : (
                  <p className="text-[11px] font-mono text-amber-300 flex items-center gap-1.5">
                    <ShieldAlert className="w-3.5 h-3.5" aria-hidden="true" />
                    Registra primero un dispositivo edge_client para poder vincular canales de
                    cámaras.
                  </p>
                )}
              </div>
            </>
          )}
        </section>
      </div>
    </div>
  );
}
