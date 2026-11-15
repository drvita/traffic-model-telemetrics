import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";

export async function GET() {
  const internalApiUrl =
    process.env.INTERNAL_API_URL || process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

  let backendConnection = false;
  try {
    const response = await fetch(`${internalApiUrl}/health`, {
      cache: "no-store",
      signal: AbortSignal.timeout(2000),
    });
    const data = (await response.json().catch(() => null)) as { status?: boolean } | null;
    backendConnection = Boolean(response.ok && data?.status === true);
  } catch {
    backendConnection = false;
  }

  const criticalEnv = {
    public_api_url: Boolean(process.env.NEXT_PUBLIC_API_URL || internalApiUrl),
    public_ws_url: Boolean(process.env.NEXT_PUBLIC_WS_URL || internalApiUrl),
    internal_api_url: Boolean(internalApiUrl),
  };

  const services = {
    web_server: true,
    backend_connection: backendConnection,
  };

  const healthy = services.web_server && services.backend_connection;
  return NextResponse.json(
    {
      status: healthy,
      services,
      models: {},
      critical_env: criticalEnv,
    },
    { status: healthy ? 200 : 503 }
  );
}
