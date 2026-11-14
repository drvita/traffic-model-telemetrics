---
name: hitl-central-backend
description: >-
  Guía técnica para desarrollar central_server con FastAPI, PostgreSQL 15 (pgvector),
  Redis 7.2 (2..8 workers), WebSockets en tiempo real para operadores HITL y el pipeline
  biométrico ONNX (det_500m, MiniFASNetV2, w600k_mbf) de la Fase 2.
---

# HITL Central Backend (`central_server`)

## Principios de Arquitectura
1. **Desacoplamiento por Colas Redis:**
   - La ingesta HTTP (`POST /api/v1/events` y `/frames`) debe responder rápido (< 150 ms): guarda imagen, persiste metadata en PostgreSQL, notifica por WebSocket y encola en Redis (`2` a `8` workers).
2. **Aislamiento Multi-Tenant Estricto:**
   - Cada `edge_device` pertenece a un único `client_id` autenticado vía `X-Device-Id` + `X-Api-Key`.
   - Las identidades `TRUSTED` (personas de confianza) se comparan **únicamente** dentro del `client_id` origen.
   - Las identidades `INTRUDER` / `SUSPECT` pueden consultarse cross-cámara para rastreo entre clientes del sistema de monitoreo.
3. **Pipeline Biométrico ONNX (Fase 2):**
   - **Detección y alineación:** `det_500m.onnx` (SCRFD) -> filtrar rostros pequeños o borrosos antes de extraer vector.
   - **Anti-spoofing:** `2.7_80x80_MiniFASNetV2.onnx` -> verificar rostro vivo real.
   - **Embedding 512d:** `w600k_mbf.onnx` -> normalizar vector L2 y consultar distancia coseno (`<=>`) en `pgvector`.
4. **Lógica de los 3 Eventos:**
   - **Rostro identificado:** `TRUSTED` -> estado `AUTO_IGNORED_TRUSTED` (sin alerta sonora); `INTRUDER` -> prioridad `CRITICAL`; `UNKNOWN` -> guardar vector en `pgvector` y turnar al operador.
   - **15s sin rostro con humano presente:** `HIGH_NO_FACE_15S` (posible evasión/pasamontañas).
   - **Humano sale antes de 15s sin rostro:** `LOW_EXITED_NO_FACE` (tránsito probable).
5. **Seguridad de Archivos y Datos:**
   - Validar MIME JPEG, tamaño máximo por frame y generar nombres UUID en servidor (nunca confiar en nombres de archivo del cliente).
