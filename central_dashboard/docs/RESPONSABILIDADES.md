# Responsabilidades y Contratos — `central_dashboard`

## 1. Rol en la Arquitectura

`central_dashboard` es la **Interfaz de Operación Humana (HITL) y Consola PWA** para empleados/monitoristas. Su objetivo es maximizar la velocidad de reacción y permitir que un solo operador atienda entre 20 y 100 clientes con el mínimo esfuerzo cognitivo.

---

## 2. Qué SÍ es responsabilidad de `central_dashboard`

1. **Experiencia de Usuario Validada con Stitch MCP**:
   - Toda interfaz nueva o ajuste visual debe diseñarse y validarse en **Stitch MCP** antes de implementarse en Next.js 16.
2. **Ejecución en el Lado del Cliente (PWA)**:
   - Mantener conexión WebSocket persistente con `central_server` (`WS /ws/operator`).
   - Reproducir alertas sonoras locales y disparar Web Notifications del navegador según la severidad del evento.
   - Renderizar carruseles/secuencias de frames (1..15) en memoria local sin sobrecargar al servidor central.
3. **Flujo de Decisión Rápida (HITL)**:
   - Mostrar al operador únicamente los datos esenciales: cliente, cámara, secuencia de fotos llegando por segundo, etiquetas de IA y botones claros de veredicto.
   - Permitir solicitar la conexión de video en tiempo real de una cámara ante eventos dudosos o críticos.
4. **Administración Operativa (Fase 2)**:
   - Permitir etiquetar un rostro capturado como *Persona de Confianza* (asociada a un cliente) o *Intruso / Sospechoso*.
   - Mostrar líneas de tiempo de aparición de un sospechoso entre múltiples cámaras.

---

## 3. Qué NO es responsabilidad de `central_dashboard`

- **NO ejecuta modelos de IA ni OpenCV en el navegador** (salvo renderizado de bounding boxes precalculados por `edge_client` o `central_server`).
- **NO se conecta directamente a la Raspberry Pi 5 ni al grabador Dahua**; toda comunicación y señalización pasa de forma segura y autenticada por `central_server`.
- **NO accede directamente a PostgreSQL ni a Redis**; consume exclusivamente API REST y WebSockets de `central_server`.
- **NO almacena credenciales de cámaras ni API Keys de dispositivos edge**.

---

## 4. Contratos de Consumo (hacia `central_server`)

| Operación | Método / Canal | Propósito |
| :--- | :--- | :--- |
| Login empleado | `POST /api/v1/auth/login` | Obtener JWT de sesión de operador |
| Listar eventos activos | `GET /api/v1/events?status=PENDING` | Cargar cola inicial al abrir la PWA |
| Ver detalle y frames | `GET /api/v1/events/{event_id}` | Obtener metadatos e imágenes 1..15 |
| Registrar veredicto HITL | `POST /api/v1/events/{event_id}/verdict` | Enviar clasificación del empleado |
| Solicitar stream en vivo | `POST /api/v1/events/{event_id}/live-stream` | Iniciar puente de cámara en tiempo real |
| Stream de alertas en vivo | `WS /ws/operator` | Recibir `EVENT_CREATED`, `EVENT_FRAME_RECEIVED`, `EVENT_AI_DECISION` |
| Etiquetar rostro (Fase 2) | `POST /api/v1/faces/label` | Marcar rostro como `TRUSTED` o `INTRUDER` |
