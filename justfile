set shell := ["bash", "-euo", "pipefail", "-c"]

env_file := env("AI_SERVER_ENV_FILE", home_directory() / ".config/ai-server/.env")
llama_swap_url := env("LLAMA_SWAP_URL", "http://100.78.185.81:8120")

# Muestra recetas disponibles
default:
    @just --list

# --- Runtime (ejecutar como jcc-local-ai) ---

# Levanta llama-swap (systemd --user) y Open WebUI (Docker rootless)
up:
    systemctl --user start llama-swap.service
    docker compose --env-file "{{env_file}}" up -d

# Detiene Open WebUI y llama-swap
down:
    docker compose --env-file "{{env_file}}" down
    systemctl --user stop llama-swap.service

# Reinicia llama-swap y Open WebUI
restart:
    systemctl --user restart llama-swap.service
    docker compose --env-file "{{env_file}}" up -d --force-recreate

# Valida llama-swap/config.yaml sin iniciar el servidor
validate:
    @set -a && source "{{env_file}}" && set +a && \
        "${HOME}/.local/bin/llama-swap" -config llama-swap/config.yaml -validate

# Estado de llama-swap, Open WebUI, modelos cargados y disco
status:
    @echo "=== systemd: llama-swap ==="
    systemctl --user status llama-swap.service --no-pager || true
    @echo ""
    @echo "=== docker compose: Open WebUI ==="
    docker compose --env-file "{{env_file}}" ps || true
    @echo ""
    @echo "=== llama-swap: modelos en VRAM (/running) ==="
    @set -a && source "{{env_file}}" && set +a && \
        curl -fsS -H "Authorization: Bearer ${LLAMA_SWAP_API_KEY}" "{{llama_swap_url}}/running" && echo "" || echo "(no accesible)"
    @echo ""
    @echo "=== models-registry.yaml vs disco ==="
    uv run python scripts/models.py status

# Últimos logs de llama-swap y Open WebUI
logs lines="50":
    @echo "=== llama-swap ==="
    journalctl --user -u llama-swap.service -n {{lines}} --no-pager || true
    @echo ""
    @echo "=== Open WebUI ==="
    docker compose --env-file "{{env_file}}" logs --tail={{lines}}

# Descarga todos los modelos activos de la GPU (ej. antes de correr model-bench)
unload:
    @set -a && source "{{env_file}}" && set +a && \
        curl -fsS -X POST -H "Authorization: Bearer ${LLAMA_SWAP_API_KEY}" "{{llama_swap_url}}/api/models/unload" && echo ""

# --- Gestión de pesos (/var/lib/ai-models/promoted) ---

# Cruza models-registry.yaml contra disco (admite --verify / --json)
models-status *args:
    uv run python scripts/models.py status {{args}}

# Descarga un modelo desde Hugging Face validando revision + sha256
models-pull id *args:
    uv run python scripts/models.py pull {{id}} {{args}}

# Promueve un modelo desde staging/ solo si coincide su sha256 en models-registry.yaml
models-promote-local id *args:
    uv run python scripts/models.py promote-local {{id}} {{args}}

# Elimina un modelo de disco si ningún slot activo de llama-swap lo referencia
models-prune id:
    uv run python scripts/models.py prune {{id}}

# --- Desarrollo y CI (jcc-agent) ---

# Ejecuta tests unitarios offline
test:
    uv run --group dev pytest -q

# Corre linter ruff
lint:
    uv run --group dev ruff check .

# Verifica formato con ruff
fmt-check:
    uv run --group dev ruff format --check .
