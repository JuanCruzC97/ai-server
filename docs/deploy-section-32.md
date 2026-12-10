# Guía de Despliegue Fase 1 — Borrador para Bitácora §32 (`jcc-home-server`)

> **Importante:** Según la regla de bitácora obligatoria del [plan maestro](plan.md#L36), registrar estos comandos en `hardware/v2/server-v2-comandos-post-instalacion.md` como **§32** con estado `⏳ Sugerido` antes de ejecutarlos en `jcc-home-server`, y luego marcar su resultado.

Todos los pasos de despliegue se ejecutan tras el **review y merge humano** del PR de Fase 1 en `main`, entrando como `jcc-local-ai` desde `jcc` mediante el alias `local-ai` (`sudo machinectl shell jcc-local-ai@`).

---

## §32.1 Instalar binario pineado de `llama-swap` (`v280`) en `/usr/local/bin`

Se instala como `jcc` (`root:root`, `0755`) para que exista una **única copia compartida e inmutable** utilizable tanto por `jcc-local-ai` (producción) como por `jcc-agent` (modo desarrollo).

```bash
# Como jcc (con sudo)
mkdir -p /tmp/llama-swap-install
cd /tmp/llama-swap-install
curl -fsSLO https://github.com/mostlygeek/llama-swap/releases/download/v280/llama-swap_280_linux_amd64.tar.gz
echo "6aa9d1b4bd0d650bf766aaf80ec8c1b8a96f334b7463ab71828ddd5207b7c9b8  llama-swap_280_linux_amd64.tar.gz" | sha256sum -c -
tar -xzf llama-swap_280_linux_amd64.tar.gz llama-swap
sudo install -o root -g root -m 0755 llama-swap /usr/local/bin/llama-swap
rm -rf /tmp/llama-swap-install
/usr/local/bin/llama-swap -version
```

## §32.2 Instalar `just` (si no está en el PATH de `jcc-local-ai`)

```bash
# Verificar si `just` ya está disponible globalmente (/usr/local/bin/just)
which just || echo "Instalar just en ~/.local/bin o /usr/local/bin desde jcc"
```

## §32.3 Clonar `ai-server` (`main`) y preparar entorno Python

```bash
# Como jcc-local-ai
cd ~
git clone https://github.com/JuanCruzC97/ai-server.git ~/ai-server
cd ~/ai-server
uv sync --no-dev
```

*(Si el repo privado requiere token o deploy key de solo lectura para `jcc-local-ai`, configurar un deploy key read-only en GitHub para `JuanCruzC97/ai-server` antes del `git clone`.)*

## §32.4 Crear archivo de secretos `~/.config/ai-server/.env` (`0600`)

```bash
# Como jcc-local-ai
mkdir -p ~/.config/ai-server
chmod 0700 ~/.config/ai-server
umask 077
cat > ~/.config/ai-server/.env <<EOF
LLAMA_SWAP_API_KEY=$(openssl rand -hex 32)
WEBUI_SECRET_KEY=$(openssl rand -hex 32)
ENABLE_SIGNUP=true
EOF
ls -la ~/.config/ai-server/.env
```

*(Anotar `LLAMA_SWAP_API_KEY` en el gestor de contraseñas para configurar los clientes en `admin-inspiron`. Tras crear la cuenta admin en Open WebUI, cambiar `ENABLE_SIGNUP=false` y correr `just restart`.)*

## §32.5 Verificar pesos existentes y descargar `qwen3-4b-q4-k-m`

```bash
# Como jcc-local-ai en ~/ai-server
just models-status --verify
just models-pull qwen3-4b-q4-k-m
just models-status --verify
```

## §32.5b Pre-descargar imágenes Docker pineadas (recomendado antes del primer request)

Las imágenes CUDA de `whisper.cpp` (~6 GB) y `llama.cpp` (~2,5 GB) tardan varios minutos en la descarga inicial y excederían el `healthCheckTimeout: 180` si `llama-swap` las baja durante el primer request. Pre-descargarlas antes de levantar el servicio:

```bash
# Como jcc-local-ai en ~/ai-server
just pull-images
```

## §32.6 Instalar y habilitar el servicio `systemd --user` de `llama-swap`

```bash
# Como jcc-local-ai en ~/ai-server
just validate
mkdir -p ~/.config/systemd/user
ln -sfn ~/ai-server/systemd/llama-swap.service ~/.config/systemd/user/llama-swap.service
systemctl --user daemon-reload
systemctl --user enable --now llama-swap.service
systemctl --user status llama-swap.service --no-pager
```

## §32.7 Levantar Open WebUI (`:8130`)

```bash
# Como jcc-local-ai en ~/ai-server
just up
just status
```

> **Nota sobre Docker rootless (`slirp4netns`):** si desde dentro del contenedor `ai-open-webui` no llegara a `http://100.78.185.81:8120/v1`, verificar con:
> ```bash
> docker exec ai-open-webui curl -fsS -o /dev/null -w "%{http_code}\n" http://100.78.185.81:8120/v1/models
> ```
> Debería devolver `401` (alcanza el socket y rechaza por falta de token).

---

## §32.8 Verificación manual end-to-end

### 1. Seguridad y red
- **Desde `jcc-agent`:** debe fallar por `agent-guard`:
  ```bash
  curl -m 3 http://100.78.185.81:8120/v1/models
  curl -m 3 http://100.78.185.81:8130/
  ```
- **Desde la LAN (`192.168.0.190`):** debe rechazarse `:8120` y `:8130`.
- **Desde la notebook (`admin-inspiron`):**
  ```bash
  # Sin API key -> 401
  curl -i http://jcc-home-server.tailed833d.ts.net:8120/v1/models
  # Con API key -> 200 (lista stt-fast, llm-notes, stt-quality)
  curl -fsS -H "Authorization: Bearer $LLAMA_SWAP_API_KEY" \
    http://jcc-home-server.tailed833d.ts.net:8120/v1/models
  ```

### 2. Verificación temprana obligatoria de `whisper-server` detrás de `llama-swap`
- Desde `admin-inspiron`, probar `POST /v1/audio/transcriptions` con un audio corto (`.wav`, `.mp3` o `.ogg`):
  ```bash
  curl -fsS -H "Authorization: Bearer $LLAMA_SWAP_API_KEY" \
    -F "file=@muestra.ogg" \
    -F "model=stt-fast" \
    -F "language=es" \
    -F "response_format=json" \
    http://jcc-home-server.tailed833d.ts.net:8120/v1/audio/transcriptions
  ```
- Abrir `http://jcc-home-server.tailed833d.ts.net:8130`, crear cuenta admin (luego pasar `ENABLE_SIGNUP=false` en `.env` y ejecutar `just restart`), probar chat con `llm-notes` y probar audio STT en Open WebUI.
- Si se detecta alguna incompatibilidad de campos multipart en `whisper-server`, documentar el uso de `/upstream/stt-fast/v1/audio/transcriptions` para Fase 2.

### 3. Hot-swap de VRAM en RTX 3060 (12 GB)
1. Invocar `stt-fast` y `llm-notes` seguidos → verificar en `nvidia-smi` que conviven (~6 GB total) y que `just status` muestra ambos en `/running`.
2. Invocar `stt-quality` → verificar en `nvidia-smi` y `/running` que `llama-swap` descarga `voice-pipeline` y carga `stt-quality` solo.
3. Volver a invocar `llm-notes` → verificar que descarga `stt-quality`.
4. Ejecutar `just unload` como `jcc-local-ai` → confirmar que `nvidia-smi` vuelve a ~0 MiB libres antes de correr benchmarks en `model-bench`.
