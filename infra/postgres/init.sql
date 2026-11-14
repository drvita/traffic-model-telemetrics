-- Habilitar extensión vectorial para embeddings faciales (w600k_mbf.onnx -> 512 dims)
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- Esquema base referencial para arranque de infraestructura (gestionado posteriormente por Alembic en central_server)
CREATE TABLE IF NOT EXISTS system_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO system_metadata (key, value)
VALUES ('schema_phase', 'bootstrap_ready')
ON CONFLICT (key) DO NOTHING;
