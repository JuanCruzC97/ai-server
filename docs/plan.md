# Plan Maestro — Ecosistema `local-ai` en `jcc-home-server`

> **Última actualización:** 2026-12-10
> **Estado global:** **Etapa 0 completada y verificada** · Próximo paso: **Fase 1 (`ai-server`)**.
> **Documentos relacionados (en sus respectivos repos):**
> - Bitácora reproducible del servidor: `hardware/v2/server-v2-comandos-post-instalacion.md` (§21–§25, §29, §31).
> - Modelo de cuentas, variantes y seguridad/backups: `cortex/docs/v2/working-methods/setup-notebook-y-servidor.md` y `cortex/docs/v2/analisis/infra-seguridad-y-backups.md`.
> - Plan del experimento de estructuración de notas: `model-bench` rama `docs/llm-notes-struct-plan`.
> - Gestión de secretos y API keys frente a agentes: [docs/secrets-management.md](secrets-management.md).

---

## 1. Objetivo

Operar un ecosistema **desacoplado en 3 repositorios independientes** sobre la RTX 3060 (12 GB) de `jcc-home-server` y consumirlo desde la notebook (`admin-inspiron`) vía **Tailscale**, reutilizando herramientas maduras para evitar reinventar la rueda:

1. **Transcripción de audio** (batch de notas/audios, modo `record` en terminal y eventual dictado desde la notebook).
2. **Procesamiento y estructuración de textos con LLMs** (`base`, `polite` y el nuevo modo estructurado evaluado en `llm-notes-struct-v0`).
3. **Chat interactivo y casos de uso agénticos con LLMs más potentes** (Open WebUI + OpenCode / Claude Code, incluyendo motores estándar y experimentales como `llama.cpp`, `vLLM`, `niko1221/strata` o `TokenWing`).
4. **Laboratorio de benchmarking reproducible** (`model-bench`), aislado en `jcc-agent` y conectado a producción (`jcc-local-ai`) mediante promoción revisada por humano (`bench promote` → PR vía `agent-gate` → review/merge → deploy).

---

## 2. Decisiones Arquitectónicas Cerradas

| Eje | Decisión |
|---|---|
| **Espacio común** | Carpeta paraguas `projects/tools/local-ai/` con **3 repos Git independientes** (`model-bench/`, `ai-server/`, `transcription-tools/`), sin monorepo ni `uv.lock` compartido. Cada repo conserva su versión de Python, lockfile, CI y ciclo de vida. |
| **Gateway + UI web** | **`llama-swap` (`:8120`)** como proxy/supervisor agnóstico de motores (OpenAI `/v1` + Anthropic `/v1/messages` + grupos VRAM + TTL + dashboard `/ui`) + **Open WebUI (`:8130`)** como frontend de chat/RAG/comparación. Soporta cualquier motor HTTP (`whisper-server`, `llama-server`, `vLLM`, `Strata`, `TokenWing`). Se descarta construir `packages/bench-chat/engine_manager.py`; se conserva `M2` (`model_alias`) y opcionalmente un script de export JSONL de Open WebUI. |
| **`anomalyco/hex`** | **Fuera del núcleo del servidor (watchlist sobre `#957`).** En el issue `#957`, el modo cliente-servidor sigue en diseño (opt-in futuro en Labs), usa protocolo propietario Hex↔`hex service` (no `/v1/audio/transcriptions` ni `llama-swap`), corre `transcribe.cpp` sin los flags pineados de `model-bench`, y Meetings hoy es solo macOS. Se aprovecha su catálogo ASR (`Parakeet`, `Qwen3-ASR`, `Cohere Transcribe`, `SenseVoice`) como candidatos para `model-bench`. |
| **Evolución de interfaces** | Arrancar con **`transcription-tools` (CLI) + Open WebUI (web) + OpenCode (agentes)** desacoplados detrás de `:8120`. Tras uso real diario, evaluar si conviene construir una interfaz unificada propia (p. ej. `local-ai-ui/`, incorporando eventualmente dictado push-to-talk o MCP sobre notas) sin tocar `model-bench` ni `ai-server`. |
| **Cuentas en el servidor** | **3 cuentas con fronteras estrictas (camino C → B de Cortex, sin duplicar `jcc-agent` en la notebook):**<br>• `jcc` — administración humana (`sudo` con contraseña, sin agentes).<br>• `jcc-agent` — desarrollo y laboratorio (Orca, agentes, `model-bench`, desarrollo de `transcription-tools` y PRs de `ai-server`, Docker rootless propio, `agent-guard`, `agent-gate`).<br>• **`jcc-local-ai`** — usuario dedicado **exclusivamente** al runtime de `ai-server` (`llama-swap` + `Open WebUI`), sin `sudo`, home `0700`, Docker rootless propio + GPU + *linger*. Aislado de la futura cuenta dedicada de producción del estudio (`nccp-tools`). |
| **Red y seguridad (Opción 2)** | Bind exclusivo a la IP de Tailscale del servidor (**`100.78.185.81:8120`** y **`:8130`**, nunca `0.0.0.0` ni LAN) + **UFW** (solo `tailscale0`) + **regla ACL de Tailscale** solo `admin-inspiron → jcc-home-server:8120,8130` con tests negativos (`DENY` para `group:app-users`, `tag:fuente-datos` y `desktop`, sin tocar `:443`) + **`apiKeys` en `llama-swap`** + **login en Open WebUI**. *(Si luego se requiere micrófono web en Open WebUI: `tailscale serve --https=8443`, nunca `:443`).* |
| **Aislamiento de `jcc-agent` en red** | `:8120` y `:8130` bloqueados por defecto para `jcc-agent` (tanto por `redes4` en `100.64.0.0/10` como por `puertos_prod` en `/etc/agent-guard.nft`). Permitir inferencia stateless desde `jcc-agent` queda como opt-in futuro (puerto/key dedicado sin `/ui`, `/unload` ni `:8130`). |
| **Almacén compartido de pesos** | **`/var/lib/ai-models/`** (fuera de los homes `0700`/`750`, preparado para montar ahí el futuro disco/NVMe) con grupo **`ai-models`** (`jcc`, `jcc-agent`, `jcc-local-ai`):<br>• `promoted/` (`jcc-local-ai:ai-models`, `2750`): `jcc-local-ai` escribe/lee; `jcc-agent` **solo lectura**.<br>• `staging/` (`jcc-agent:ai-models`, `2775`): `jcc-agent` descarga y prueba candidatos.<br>Inventario inmutable en git: **`ai-server/models-registry.yaml`** + CLI `models status/pull/promote-local/prune` con verificación `sha256`. |
| **`llm-notes-struct-v0` vs `transcription-tools`** | Repos separados, **contrato de tarea unificado**. Todo benchmarking de postprocesamiento vive en `model-bench` (se jubila `scripts/research/compare_postprocess_setups.py`). `transcription-tools` adopta el prompt/formato ganador como modo `--mode structured`. |
| **Bitácora obligatoria** | Todo comando sugerido para `jcc-home-server` se registra primero en `hardware/v2/server-v2-comandos-post-instalacion.md` con estado `⏳ Sugerido` para que el servidor sea 100% replicable al migrar al NVMe definitivo. |

---

## 3. Arquitectura y Layout

```mermaid
flowchart TB
    subgraph NB["Notebook: admin-inspiron (100.66.177.73 · usuario jcc)"]
        TT["transcription-tools (CLI cliente)\ntranscribe · postprocess · record · recent"]
        BR["Browser → Open WebUI (:8130)\nGitHub (review & merge PRs)"]
        OC["Orca modo 2 / OpenCode / Claude Code\n(cliente agéntico → :8120)"]
    end

    subgraph SRV["Servidor: jcc-home-server (100.78.185.81 · RTX 3060 12 GB)"]
        subgraph U_AI["Cuenta jcc-local-ai (home 0700 · sin sudo · Docker rootless + linger)"]
            LS["llama-swap (100.78.185.81:8120)\napiKeys · /v1 · /v1/messages · /ui"]
            OW["Open WebUI (100.78.185.81:8130)\nAuth obligatoria · volumen historial"]
            G1["voice-pipeline (swap: false)\nstt-fast ~2 GB + llm-notes ~4 GB"]
            G2["heavy-exclusive (exclusive: true)\nstt-quality | llm-agentic (llama.cpp / vLLM / Strata)"]
        end

        subgraph SHARED["Almacén Compartido: /var/lib/ai-models/ (grupo ai-models)"]
            MP["promoted/ (jcc-local-ai:ai-models 2750)\njcc-agent SOLO LECTURA · sha256 verificado"]
            MS["staging/ (jcc-agent:ai-models 2775)\ncandidatos en prueba de model-bench"]
        end

        subgraph U_AG["Cuenta jcc-agent (home 750 · sin sudo · Docker rootless · agent-guard)"]
            MB["model-bench (:8123 efímero)\nbench-asr · bench-llm · bench judge · bench promote"]
            DEV["Desarrollo con agentes (Orca)\ntranscription-tools · PRs de ai-server"]
        end

        GATE["agent-gate (GitHub App)\npush ramas no protegidas + PRs (sin merge)"]
    end

    TT -->|"Tailscale ACL + apiKey :8120"| LS
    OC -->|"Tailscale ACL + apiKey :8120"| LS
    BR -->|"Tailscale ACL + login :8130"| OW
    OW -->|"http://100.78.185.81:8120/v1"| LS
    LS --> G1
    LS --> G2
    G1 -.->|"montado :ro"| MP
    G2 -.->|"montado :ro"| MP
    MB -.->|"lee promoted :ro / escribe staging"| MP
    MB -.->|"descarga candidatos"| MS
    OC -->|"Tailscale SSH (jcc-agent)"| DEV
    DEV -->|"agent-gate push / pr"| GATE
    MB -->|"bench promote → PR"| GATE
    BR -.->|"merge humano → pull en jcc-local-ai"| U_AI
```

### Layout de carpetas en `jcc-home-server`

```text
/home/jcc-agent/juancruz/projects/tools/local-ai/   # desarrollo + laboratorio
├── model-bench/           # models -> /var/lib/ai-models/staging
├── ai-server/             # clon de desarrollo (PRs vía agent-gate)
└── transcription-tools/   # clon de desarrollo (PRs vía agent-gate)

/home/jcc-local-ai/                                 # runtime 24/7 (solo main revisado)
├── ai-server/             # checkout limpio de main
└── .config/ai-server/.env # (0600) LLAMA_SWAP_API_KEY y secretos locales

/var/lib/ai-models/                                 # almacén compartido (grupo ai-models)
├── promoted/{whisper,gguf,hf,faster-whisper,parakeet}   # jcc-local-ai:ai-models (2750)
└── staging/{whisper,gguf,hf,faster-whisper,parakeet}    # jcc-agent:ai-models (2775)
```

---

## 4. Estado Actual — Etapa 0 (COMPLETADA el 2026-12-10)

Todos los comandos ejecutados y sus resultados están registrados en `hardware/v2/server-v2-comandos-post-instalacion.md` (**§31.1–§31.16**).

### Qué quedó implementado y verificado
- **Cuenta `jcc-local-ai` (UID 1002):**
  - Home `/home/jcc-local-ai` en `0700`, sin `sudo`, `Linger=yes`, `subuid`/`subgid` `231072:65536`.
  - Límites de recursos en `user-1002.slice`: `MemoryHigh=20G`, `MemoryMax=22G`, `CPUQuota=1200%`, `CPUWeight=80`, `IOWeight=80`, `TasksMax=4096`.
  - Alias `local-ai` en `~jcc/.bashrc` (`sudo machinectl shell jcc-local-ai@`). No se habilita Tailscale SSH directo a `jcc-local-ai` por diseño (entrar siempre vía `jcc` + `sudo machinectl`).
  - `uv 0.13.13` instalado en `~/.local/bin`.
  - **Docker rootless `29.10.1`** (`rootless *`, `/run/user/1002/docker.sock`, dentro de `user-1002.slice`) con `"ip": "127.0.0.1"` y runtime `nvidia` (sin DNS públicos por ahora; `wget` a internet verificado OK).
  - **GPU validada en Docker rootless:** tras actualizarse el driver vía unattended-upgrades y reiniciar al kernel **`7.0.0-48-generic`**, `docker run --rm --gpus all ubuntu nvidia-smi` mostró `NVIDIA GeForce RTX 3060`, driver **`595.112.07`**, CUDA `13.2`, `12288 MiB`.
  - **Bind explícito a Tailscale validado:** `docker run -p 100.78.185.81:8199:80` publicó `80/tcp -> 100.78.185.81:8199` correctamente bajo `slirp4netns`.
- **Almacén compartido `/var/lib/ai-models/` (grupo `ai-models`, GID 1003):**
  - Frontera de permisos probada con éxito: `jcc-local-ai` escribe `promoted/`; `jcc-agent` lee `promoted/` pero recibe permiso denegado al intentar escribir; `jcc-agent` escribe `staging/`.
  - Migrados **29,2 GB** existentes desde `~jcc-agent/data/model-bench/models/` a `staging/` (`faster-whisper`, `hf`: Qwen3-ASR-0.6B/1.7B y Voxtral-Mini-3B-2507, `parakeet`: f16 y q8_0, `whisper`: large-v3, turbo, turbo-q8_0, turbo-q5_0, silero-v5.1.2).
  - Promovidos a `promoted/whisper/` con `sha256sum` verificados:
    - `ggml-large-v3.bin`: `64d182b440b98d5203c4f9bd541544d84c605196c4f7b845dfa11fb23594d1e2`
    - `ggml-large-v3-turbo.bin`: `1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69`
    - `ggml-silero-v5.1.2.bin`: `29940d98d42b91fbd05ce489f3ecf7c72f0a42f027e4875919a28fb4c04ea2cf`
  - Copia vieja `~/data/model-bench/models` eliminada (`138G` usados / `69G` libres en `/dev/sda2`).
- **Espacio `local-ai/` en `jcc-agent` + GitHub + Orca:**
  - `model-bench/` movido a `~/juancruz/projects/tools/local-ai/model-bench` con sus 3 worktrees reparados (`feat/asr-quant-beam-vad`, `.worktrees/chat-lab`, `.worktrees/llm-notes-plan`), 69 entradas intactas en `results/`, `models -> /var/lib/ai-models/staging`, `.venv` reconstruido (`94 passed`), y `dry-run` verde sobre `asr-notes-es@1.1.0`.
  - Repo privado `JuanCruzC97/ai-server` creado; `ai-server` y `transcription-tools` autorizados en la GitHub App y en `/etc/agent-gate/repos.conf` (`4 repos OK, 0 con fallas`) y clonados bajo `local-ai/`.
  - Los 3 repos (`ai-server`, `model-bench`, `transcription-tools`) registrados en Orca bajo `jcc-home-server` con las rutas nuevas.
- **Seguridad de red:**
  - `/etc/agent-guard.nft` actualizado con `puertos_prod = { 3389, 4200, 8000, 8120, 8130 }` y recargado (`active`).
  - Consola de Tailscale actualizada con `jcc-home-server` (`100.78.185.81`), regla `:8120, 8130` exclusiva para `admin-inspiron` (`100.66.177.73`), y tests positivos/negativos en verde.

### Pendientes menores de higiene (Etapa 0)
- [x] En Orca (`jcc-home-server`): poner `externalWorktreeVisibility` en `show` para los 3 repos y agregar `local-ai/` como `--kind folder` *(completado el 2026-12-10; ocultar clones `local` de la notebook queda opcional desde la notebook)*.
- [x] En `jcc-agent`: borrar el respaldo temporal `~/results-backup-20261210` una vez conforme *(verificado idéntico con `diff -rq` y eliminado el 2026-12-10)*.
- [ ] En `nccp-tools`: reflejar el diff de la política de Tailscale en `packages/interfaces/webapp/deploy/tailscale-acl.jsonc`.
- [ ] Nota futura: si se agrega un firewall de salida LAN para `jcc-local-ai`, sumar `"dns": ["1.1.1.1", "1.0.0.1"]` a `~jcc-local-ai/.config/docker/daemon.json`.

---

## 5. Plan Detallado de Fases Pendientes

### Fase 1 — Infraestructura de Serving en `ai-server/` (`llama-swap` + `Open WebUI` + `models-registry.yaml`)

Se desarrolla en `jcc-agent` (`~/juancruz/projects/tools/local-ai/ai-server`), se revisa/mergea por PR y se despliega en `/home/jcc-local-ai/ai-server/` (registrando el despliegue como **§32** en la bitácora del servidor).

#### 1.1 `models-registry.yaml` y `scripts/models.py`
Inventario declarativo **inmutable (append-only)** de todos los modelos descargados/probados (sigan en disco o se hayan borrado para liberar espacio):

```yaml
models:
  whisper-large-v3-turbo:
    kind: whisper                     # whisper | gguf | hf | parakeet
    repo: ggerganov/whisper.cpp
    filename: ggml-large-v3-turbo.bin
    revision: <commit-sha-hf>
    relpath: whisper/ggml-large-v3-turbo.bin
    sha256: 1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69
    size_mb: 1624
    added_at: "2026-11-26"
    notes: "Ganador ASR trade-off en asr-notes-es@1.1.0"
```

Comandos vía `just` (corriendo con `uv` de `jcc-local-ai` sobre `MODELS_DIR=/var/lib/ai-models/promoted`):
- `just models-status`: cruza `models-registry.yaml` vs disco en vivo → muestra `present` (tamaño real) o `evicted` (borrado pero 100% re-descargable).
- `just models-pull <id>`: descarga con `huggingface_hub` la `revision` exacta a `promoted/<relpath>` y valida `sha256` antes de aceptar el archivo.
- `just models-promote-local <id>`: copia desde `/var/lib/ai-models/staging/<relpath>` a `promoted/<relpath>` **solo si coincide el `sha256` declarado en `models-registry.yaml`** (evita re-descargar modelos recién probados en `model-bench` sin confiar a ciegas en `jcc-agent`).
- `just models-prune <id>`: verifica que ningún slot activo de `llama-swap/config.yaml` lo referencie y borra el archivo del disco manteniendo intacta la entrada en git.

#### 1.2 `llama-swap/config.yaml`
- Escucha en `100.78.185.81:8120` con `apiKeys: ["${env.LLAMA_SWAP_API_KEY}"]`.
- **Grupo `voice-pipeline` (`swap: false`, `exclusive: false`):** conviven simultáneamente en los 12 GB de la RTX 3060 (~6–7 GB total):
  - `stt-fast`: `whisper-server` (imagen pineada `ghcr.io/ggml-org/whisper.cpp:main-cuda-231638a0717b7822784297e5980965ffcec05810`, ganador ASR vigente — confirmar al mergear `feat/asr-quant-beam-vad` si pasa a `turbo-q8_0` + `beam_size 1`).
  - `llm-notes`: `llama-server` (imagen pineada) con el modelo ganador de `llm-notes-struct-v0` (4B–8B Q4).
- **Grupo `heavy-exclusive` (`swap: true`, `exclusive: true`):** al activarse descarga `voice-pipeline` y usa toda la GPU:
  - `stt-quality`: `whisper-server` con `ggml-large-v3.bin` + VAD (~4,1 GB).
  - `llm-agentic` / perfiles experimentales (`llama-server`, `vLLM`, `niko1221/strata`, `TokenWing`, etc.).
- Todos los contenedores corren en el Docker rootless de `jcc-local-ai`, montando `/var/lib/ai-models/promoted:/data:ro`, con `cmdStop: "docker stop ..."` y `ttl` automático (ej. `600s`).

#### 1.3 `compose.yaml`, servicio `systemd --user` y `justfile`
- **Open WebUI (`compose.yaml`):** imagen pineada `ghcr.io/open-webui/open-webui:vX.Y.Z`, bind `100.78.185.81:8130:8080`, volumen persistente `ai-open-webui:/app/backend/data`, preconfigurado contra `http://100.78.185.81:8120/v1` con `${LLAMA_SWAP_API_KEY}`.
- **`llama-swap`:** binario Go pineado corriendo como servicio `systemd --user` de `jcc-local-ai` (`After=docker.service`, con pre-check de que `100.78.185.81` esté disponible al arranque) ejecutando `docker run --rm ...` contra el socket `/run/user/1002/docker.sock`.
- **`justfile`:** `up`, `down`, `status`, `unload` (`POST /unload` con `apiKey` para vaciar la VRAM antes de correr benchmarks en `model-bench`), `models-status`, `models-pull`, `models-promote-local`, `models-prune`, y (opcional) `chat-export` para exportar chats de Open WebUI a JSONL.

#### 1.4 Verificación temprana obligatoria de Fase 1
- Comprobar empíricamente si `whisper-server` detrás de `llama-swap` con `--request-path /v1/audio/transcriptions --inference-path ""` funciona limpio con Open WebUI (`AUDIO_STT_ENGINE=openai`) y `transcription-tools`. Si hay incompatibilidades de campos multipart con la build pineada, `transcription-tools` usará `/upstream/<model>/inference` de `llama-swap` bajo el mismo `:8120`.

---

### Fase 2 — Backends HTTP Livianos en `transcription-tools/`

Desacopla `transcription-tools` para correr desde la notebook (sin Docker, CUDA ni pesos locales) apuntando a `http://jcc-home-server.tailed833d.ts.net:8120` por Tailscale, manteniendo `local` (CPU) y `openrouter` como fallbacks.

- **Config (`default.yaml` y `config/__init__.py`):**
  - Separar `SUPPORTED_STT_BACKENDS` (`local`, `openrouter`, `whisper-cpp`, `openai-compat`) y `SUPPORTED_LLM_BACKENDS` (`local`, `openrouter`, `openai-compat`).
  - Nuevas claves de recurso: `stt_base_url`, `stt_model_remote`, `postprocess_base_url`, `postprocess_model_remote`, `postprocess_extra_body`, `bench_provenance` (trazado automáticamente en cada JSON de salida).
  - `server_api_key` desde `.env` (nunca en YAML ni volcada en JSON, igual que `api_key`).
- **Backends nuevos (cero dependencias externas, reutilizando `post_with_retries`):**
  - `backends/whisper_cpp.py` (implementa `SttLike`).
  - `backends/openai_compat_llm.py` (implementa `LLMLike` con `response_format: JSON_SCHEMA` + `extra_body`).
- **Perfiles de ejemplo:** `gpu-fast.yaml` (`stt-fast` + `llm-notes` para `record`), `gpu-quality.yaml` (`stt-quality` + `llm-notes` para batch), `cpu-local.yaml` (offline).
- **Limpieza:** deprecar `scripts/research/compare_postprocess_setups.py` en favor de `model-bench`.

---

### Fase 3 — Cierre ASR + `M2` + Experimento `llm-notes-struct-v0` en `model-bench/`

Trabajado en `jcc-agent` en `~/juancruz/projects/tools/local-ai/model-bench`:

1. **Cerrar y mergear `feat/asr-quant-beam-vad`:** consolidar el ganador ASR definitivo (p. ej. `turbo-q8_0` + `beam_size 1` + glosario / VAD) y promover el archivo si cambia respecto a `ggml-large-v3-turbo.bin`.
2. **`M2` en `bench-engines` (`factory.py`, `engines/vllm/compose.yaml`, `engines/llama-cpp/compose.yaml`):**
   - `MODEL_ALIAS` parametrizable (`${MODEL_ALIAS:-bench}`), manteniendo `bench` como default para no alterar ningún `config_id` histórico.
   - Soporte configurable de `BENCH_MODELS_DIR` (resolución en `promoted/` + `staging/`) y agregar `models` a `.worktreelink`.
   - Soporte opcional de `response_format` y `extra_body` en `OpenAICompatEngine` (`remote.py`) para poder evaluar tanto Markdown libre como JSON Schema estricto.
3. **Ejecutar `llm-notes-struct-v0`** (siguiendo el plan de `docs/llm-notes-struct-plan`):
   - `datasets/prep-scripts/build_notes_struct_es.py` con `--samples-jsonl` explícito.
   - `docs/datasets/notes-struct-style-guide.md` + curation de las 12 golds + freeze de `notes-struct-es@1.0.0`.
   - Métricas `format_ok` y `chrf` en `bench_llm/quality.py` + subcomando `bench judge <run_id>`.
   - Grid 4B–8B en RTX 3060 → corrida → análisis en `analysis/compare_llm_runs.py` para definir el ganador de `llm-notes`.

---

### Fase 4 — Promoción Reproducible (`bench promote`) + Modo `structured` en `transcription-tools/`

Cierra el ciclo completo laboratorio → producción sin copy-paste manual:

- **`bench promote <run_id> --slot <nombre>`** en `model-bench/packages/bench-core/`:
  - Lee `results/<run_id>/summary.json` y reutiliza `whisper_args` / `llama_args` / `vllm_args` de `factory.py`.
  - Emite:
    1. Bloque listo para `ai-server/llama-swap/config.yaml` (imagen pineada, `sha256`, flags exactos, comentarios con `run_id` y métricas).
    2. Entrada para `ai-server/models-registry.yaml`.
    3. YAML `--config` para `transcription-tools` con `bench_provenance` completo.
- **Contratos por modo en `transcription-tools`** (`postprocessor.py`, `postprocess/schema.py`):
  - `base` / `polite`: conservan el JSON `{corrected_text, topic, audio_type}`.
  - `structured`: adopta el prompt y formato ganador de `llm-notes-struct-v0`, manteniendo compatibilidad con `record`, `recent` y `clipboard`.

---

### Fase 5 — Clientes Agénticos desde Notebook y Evolución de Interfaces

- **OpenCode en notebook:** provider `@ai-sdk/openai-compatible` apuntando a `http://jcc-home-server.tailed833d.ts.net:8120/v1` con `LLAMA_SWAP_API_KEY` y slots `llm-agentic`.
- **Claude Code / clientes Anthropic en notebook:** `ANTHROPIC_BASE_URL=http://jcc-home-server.tailed833d.ts.net:8120`.
- **Evaluación posterior de interfaz unificada:** tras el uso real diario con `transcription-tools` + Open WebUI + OpenCode, decidir si amerita crear un cuarto repo hermano `local-ai-ui/` (o dictado push-to-talk + MCP sobre notas) consumiendo el mismo `:8120`.

---

## 6. Plan de Verificación

### Tests automatizados
- **`ai-server` (Fase 1):** tests unitarios de `scripts/models.py` (`status`, `pull` con verificación `sha256`, `promote-local` rechazando checksum alterado, `prune` bloqueado si el modelo está en uso en `llama-swap/config.yaml`).
- **`transcription-tools` (Fases 2 y 4):** `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy` — suite 100% offline cubriendo `WhisperCppBackend`, `OpenAICompatLLMBackend`, exclusión de `server_api_key` en JSON, `bench_provenance` y modo `structured`.
- **`model-bench` (Fases 3 y 4):** `just test` y `just lint` cubriendo `M2` (`model_alias`), `build_notes_struct_es.py`, `format_ok`/`chrf` y `bench promote`.

### Verificación manual end-to-end (en `jcc-home-server` + notebook)
1. **Seguridad y red:**
   - Desde `jcc-agent`: `curl http://100.78.185.81:8120` y `:8130` rechazados por `agent-guard`.
   - Desde la LAN (`192.168.0.190:8120` y `:8130`): rechazado (bind exclusivo a Tailscale + UFW).
   - Desde la notebook (`admin-inspiron`): `curl http://jcc-home-server.tailed833d.ts.net:8120/v1/models` devuelve `401` sin API key y `200` con `Authorization: Bearer ...`.
2. **Hot-swap VRAM en RTX 3060:**
   - Invocar `stt-fast` + `llm-notes`: verificar en `nvidia-smi` que conviven (~6–7 GB VRAM).
   - Invocar `llm-agentic` desde Open WebUI u OpenCode: verificar que `llama-swap` descarga `voice-pipeline` y levanta el modelo pesado sin OOM.
   - Ejecutar `just unload`: confirmar `nvidia-smi` en ~0 MB antes de correr un benchmark en `model-bench`.
3. **Flujo `transcription-tools` desde notebook:**
   - `transcription-tools transcribe --config configs/gpu-fast.yaml --postprocess <audio>` → JSON con transcripción, postprocesamiento y `bench_provenance`.
   - `transcription-tools record --config configs/gpu-fast.yaml --postprocess` → grabación en notebook, inferencia en RTX 3060 y copiado con `c`.
