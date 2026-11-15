import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const PORT = Number(process.env.PORT || 3000);
const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const INTERNAL_API_URL = process.env.INTERNAL_API_URL || API_URL;

console.log("[central_dashboard] Iniciando servidor web...");

const pkgPath = path.join(__dirname, "package.json");
const hasNextConfig =
  fs.existsSync(path.join(__dirname, "next.config.ts")) ||
  fs.existsSync(path.join(__dirname, "next.config.mjs")) ||
  fs.existsSync(path.join(__dirname, "next.config.js"));

if (hasNextConfig && fs.existsSync(pkgPath)) {
  const pkg = JSON.parse(fs.readFileSync(pkgPath, "utf-8"));
  const hasNextBuild = fs.existsSync(path.join(__dirname, ".next", "BUILD_ID"));
  const isDev = process.env.APP_ENV === "development" && !hasNextBuild;
  const scriptName = isDev && pkg.scripts?.dev
    ? "dev"
    : hasNextBuild && pkg.scripts?.start
      ? "start"
      : pkg.scripts?.dev
        ? "dev"
        : null;

  if (scriptName) {
    const child = spawn("npm", ["run", scriptName, "--", "-p", String(PORT), "-H", "0.0.0.0"], {
      cwd: __dirname,
      stdio: "inherit",
      env: process.env,
    });
    child.on("exit", (code) => process.exit(code ?? 0));
  } else {
    startPlaceholderServer();
  }
} else {
  startPlaceholderServer();
}

async function checkBackendHealth() {
  try {
    const response = await fetch(`${INTERNAL_API_URL}/health`, {
      signal: AbortSignal.timeout(2000),
    });
    const data = await response.json().catch(() => null);
    return Boolean(response.ok && data?.status === true);
  } catch {
    return false;
  }
}

function startPlaceholderServer() {
  console.log(`[central_dashboard] Escuchando placeholder en :${PORT}`);
  http
    .createServer(async (req, res) => {
      const cleanPath = (req.url || "/").split("?")[0];
      if (cleanPath === "/health" || cleanPath === "/api/health") {
        const backendConnection = await checkBackendHealth();
        const criticalEnv = {
          public_api_url: Boolean(process.env.NEXT_PUBLIC_API_URL),
          public_ws_url: Boolean(process.env.NEXT_PUBLIC_WS_URL),
          internal_api_url: Boolean(process.env.INTERNAL_API_URL),
        };
        const services = {
          web_server: true,
          backend_connection: backendConnection,
        };
        const healthy =
          services.web_server &&
          services.backend_connection &&
          Object.values(criticalEnv).every(Boolean);

        res.writeHead(healthy ? 200 : 503, { "Content-Type": "application/json" });
        res.end(
          JSON.stringify({
            status: healthy,
            services,
            models: {},
            critical_env: criticalEnv,
          })
        );
        return;
      }

      res.writeHead(200, { "Content-Type": "text/plain; charset=utf-8" });
      res.end("OK\n");
    })
    .listen(PORT, "0.0.0.0");
}
