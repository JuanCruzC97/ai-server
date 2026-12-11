set shell := ["bash", "-euo", "pipefail", "-c"]

env_file := env("AI_SERVER_ENV_FILE", home_directory() / ".config/ai-server/.env")
llama_swap_bin := env("LLAMA_SWAP_BIN", "/usr/local/bin/llama-swap")
llama_swap_url := env("LLAMA_SWAP_URL", "http://100.78.185.81:8120")

# Parámetros de desarrollo en jcc-agent (loopback puro, sin .env real)
dev_listen := env("DEV_LLAMA_SWAP_LISTEN", "127.0.0.1:18120")
dev_start_port := env("DEV_START_PORT", "20001")
# En Docker rootless de jcc-agent, staging/ (dueño jcc-agent) es legible dentro del contenedor;
# promoted/ (2750, dueño jcc-local-ai) no mapea grupos suplementarios en userns.
dev_models_dir := env("DEV_MODELS_DIR", "/var/lib/ai-models/staging")
dev_api_key := env("DEV_LLAMA_SWAP_API_KEY", "dev-only-not-secret")
dev_webui_secret := env("DEV_WEBUI_SECRET_KEY", "dev-only-not-secret")
dev_runtime_dir := env("XDG_RUNTIME_DIR", "/tmp") / "ai-server-dev"
dev_config_tmp := dev_runtime_dir / "llama-swap-dev.yaml"
dev_bridge_sock := dev_runtime_dir / "llama-swap-dev.sock"

# Muestra recetas disponibles
default:
    @just --list

# --- Runtime de producción (ejecutar como jcc-local-ai) ---

# Pre-descarga las imágenes Docker pineadas (whisper.cpp, llama.cpp y Open WebUI)
# para evitar timeouts en el primer request de llama-swap.
pull-images:
    @uv run python -c 'import yaml; cfg = yaml.safe_load(open("llama-swap/config.yaml")); m = cfg["macros"]; print(m["whisper-image"]); print(m["llama-image"])' | xargs -r -n1 docker pull
    @uv run python -c 'import yaml; cfg = yaml.safe_load(open("compose.yaml")); print(cfg["services"]["open-webui"]["image"])' | xargs -r -n1 docker pull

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
        "{{llama_swap_bin}}" -config llama-swap/config.yaml -validate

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

# Descarga todos los modelos activos de la GPU (ej. antes de correr model-bench o dev)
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

# --- Modo desarrollo en jcc-agent (loopback 127.0.0.1:18120 / :18130) ---

# Renderiza config dev temporal (startPort=20001; monta DEV_MODELS_DIR, default staging/)
_dev-render-config:
    @mkdir -p "{{dev_runtime_dir}}"
    @chmod 0700 "{{dev_runtime_dir}}"
    @uv run python scripts/dev_config.py \
        --output "{{dev_config_tmp}}" \
        --start-port "{{dev_start_port}}" \
        --models-dir "{{dev_models_dir}}"

# Valida la configuración dev sin iniciar llama-swap
dev-validate: _dev-render-config
    LLAMA_SWAP_API_KEY="{{dev_api_key}}" "{{llama_swap_bin}}" -config "{{dev_config_tmp}}" -validate

# Ejecuta llama-swap + puente Unix en primer plano en 127.0.0.1:18120 (liberar VRAM en jcc-local-ai antes)
dev-swap: _dev-render-config
    @echo 'Iniciando llama-swap dev en http://{{dev_listen}} (key dummy: {{dev_api_key}})'
    @echo 'Modelos montados desde: {{dev_models_dir}}'
    @echo 'Tip: asegurate de tener la VRAM libre (just unload en jcc-local-ai).'
    @target_host="${DEV_LLAMA_SWAP_LISTEN:-127.0.0.1:18120}"; \
    host_part="${target_host%:*}"; \
    port_part="${target_host##*:}"; \
    uv run python scripts/dev_unix_bridge.py \
        --socket "{{dev_bridge_sock}}" \
        --target-host "${host_part}" \
        --target-port "${port_part}" & \
    bridge_pid=$!; \
    trap 'kill "${bridge_pid}" 2>/dev/null || true; rm -f "{{dev_bridge_sock}}"' EXIT INT TERM; \
    LLAMA_SWAP_API_KEY="{{dev_api_key}}" "{{llama_swap_bin}}" -config "{{dev_config_tmp}}" -listen "{{dev_listen}}"

# Levanta Open WebUI dev (127.0.0.1:18130) + sidecar puente hacia llama-swap dev (:18120)
dev-webui-up:
    @mkdir -p "{{dev_runtime_dir}}"
    @chmod 0700 "{{dev_runtime_dir}}"
    DEV_BRIDGE_DIR="{{dev_runtime_dir}}" LLAMA_SWAP_API_KEY="{{dev_api_key}}" \
        WEBUI_SECRET_KEY="{{dev_webui_secret}}" ENABLE_SIGNUP=true \
        docker compose -f compose.yaml -f compose.dev.yaml up -d

# Detiene Open WebUI dev y el sidecar puente
dev-webui-down:
    DEV_BRIDGE_DIR="{{dev_runtime_dir}}" LLAMA_SWAP_API_KEY="{{dev_api_key}}" \
        WEBUI_SECRET_KEY="{{dev_webui_secret}}" ENABLE_SIGNUP=true \
        docker compose -f compose.yaml -f compose.dev.yaml down

# Descarga modelos de la GPU en la instancia llama-swap dev (:18120)
dev-unload:
    curl -fsS -X POST -H "Authorization: Bearer {{dev_api_key}}" "http://{{dev_listen}}/api/models/unload" && echo ""

# Estado de llama-swap dev y Open WebUI dev
dev-status:
    @echo "=== llama-swap dev (/running) ==="
    @curl -fsS -H "Authorization: Bearer {{dev_api_key}}" "http://{{dev_listen}}/running" && echo "" || echo "(no corriendo en {{dev_listen}})"
    @echo ""
    @echo "=== Open WebUI dev ==="
    DEV_BRIDGE_DIR="{{dev_runtime_dir}}" LLAMA_SWAP_API_KEY="{{dev_api_key}}" \
        WEBUI_SECRET_KEY="{{dev_webui_secret}}" ENABLE_SIGNUP=true \
        docker compose -f compose.yaml -f compose.dev.yaml ps || true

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
