# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Read-only MCP Streamable HTTP server (`central_server/app/mcp/`) mounted at `POST /mcp` with fail-closed API Key auth (`X-MCP-Api-Key` / `Authorization: Bearer`), strict Pydantic v2 validation, and 4 tools (`list_risk_events`, `get_event_evidence`, `get_camera_stats`, `list_cameras`) backed by `app/services/surveillance_queries.py` (`SPEC-008`).
- Independent Edge deployment manifest `docker-compose.edge.yml` decoupled from the central plane (`SPEC-009`).
- Synthetic Edge event burst simulator `central_server/scripts/simulate_edge_events.py` (`LOW`, `MEDIUM`, `HIGH`) with smoke test (`SPEC-009`).
- Architectural Fitness Functions via `import-linter` in `central_server/pyproject.toml` enforcing clean layers (`api`/`mcp` -> `services` -> `models`) and read-only MCP boundaries (`SPEC-010`).
- Apache License 2.0 (`LICENSE`), portfolio `README.md`, and `CHANGELOG.md` (`SPEC-011`).

### Changed
- Removed `edge_client` from `docker-compose.yml` so the central plane never requires `edge_client/.env`, and exposed `MCP_ENABLED` / `MCP_API_KEY` env vars (`SPEC-009`).
- Updated `central_dashboard` to the dark SOC visual identity (`#0B0F14` background, `#131A22` panels, `#1F2937` borders, `#06B6D4` cyan primary, solid severity semaphore `#DC2626`/`#EA580C`/`#D97706`/`#0284C7`, zero gradients, `IBM Plex Sans` + `IBM Plex Mono`) (`SPEC-010`).
- Documented `MCP_ENABLED` and `MCP_API_KEY` in `.env.example` and `central_server/.env.example` (`SPEC-011`).
