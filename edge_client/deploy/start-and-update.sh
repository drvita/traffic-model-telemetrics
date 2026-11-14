#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(cd "${APP_DIR}/.." && pwd)"
AUTO_UPDATE="${EDGE_AUTO_UPDATE:-false}"

cd "${APP_DIR}"

# Auto-actualización opcional (Fase 2 / OTA ligero) cuando hay conectividad
if [ "${AUTO_UPDATE}" = "true" ] && command -v git >/dev/null 2>&1; then
  echo "[edge_client] Verificando actualizaciones en Git..."
  if git -C "${REPO_ROOT}" pull --ff-only; then
    if [ -x "${APP_DIR}/venv/bin/pip" ]; then
      "${APP_DIR}/venv/bin/pip" install --no-cache-dir -r "${APP_DIR}/requirements.txt" || true
    fi
  else
    echo "[edge_client] Sin acceso a remoto o conflicto; continuando con versión local."
  fi
fi

PYTHON_BIN="${APP_DIR}/venv/bin/python"
if [ ! -x "${PYTHON_BIN}" ]; then
  PYTHON_BIN="$(command -v python3)"
fi

exec "${PYTHON_BIN}" "${APP_DIR}/run.py"
