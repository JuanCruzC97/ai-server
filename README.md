# ai-server

Infraestructura declarativa de serving del ecosistema `local-ai` en `jcc-home-server` (RTX 3060 12 GB), operada bajo la cuenta dedicada `jcc-local-ai` y consumida desde la notebook vía Tailscale.

## Componentes

- **[llama-swap/config.yaml](llama-swap/config.yaml):** gateway HTTP en `100.78.185.81:8120` con `apiKeys`, gestión de grupos de VRAM (`voice-pipeline` y `heavy-exclusive`) y contenedores efímeros sobre Docker rootless.
- **[compose.yaml](compose.yaml):** Open WebUI en `100.78.185.81:8130` preconfigurado contra `:8120` (chat + STT).
- **[systemd/llama-swap.service](systemd/llama-swap.service):** unidad `systemd --user` para `jcc-local-ai` con pre-check de la interfaz `tailscale0`.
- **[models-registry.yaml](models-registry.yaml) + [scripts/models.py](scripts/models.py):** inventario declarativo append-only de pesos y CLI con verificación `sha256` (`status`, `pull`, `promote-local`, `prune`).
- **[docs/plan.md](docs/plan.md):** plan maestro del ecosistema `local-ai`.
- **[docs/deploy-section-32.md](docs/deploy-section-32.md):** guía reproducible de despliegue y verificación end-to-end (§32).
- **[docs/secrets-management.md](docs/secrets-management.md):** análisis y arquitectura recomendada de gestión de secretos y API keys frente a agentes en `jcc-home-server`.

## Uso rápido

### Desarrollo (`jcc-agent`)
```bash
uv sync --group dev
just test
just lint
just fmt-check

# Modo desarrollo local (127.0.0.1:18120 y :18130, sin .env real;
# monta /var/lib/ai-models/staging por defecto por userns de Docker rootless;
# recordar correr `just unload` en jcc-local-ai antes para liberar la GPU):
just pull-images     # solo la primera vez
just dev-validate
just dev-swap        # llama-swap + puente Unix en primer plano (Ctrl+C para detener)
just dev-webui-up    # Open WebUI dev (127.0.0.1:18130) + sidecar llama-swap-bridge
just dev-webui-down
# Desde la notebook (opcional, sin tocar firewall ni Tailscale ACL):
# ssh -L 18120:127.0.0.1:18120 -L 18130:127.0.0.1:18130 jcc-agent@jcc-home-server
```

### Operación (`jcc-local-ai`)
```bash
just models-status --verify
just models-pull qwen3-4b-q4-k-m
just validate
just up
just status
just unload   # vacía VRAM antes de correr benchmarks en model-bench
```
