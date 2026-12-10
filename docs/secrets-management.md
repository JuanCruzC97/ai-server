# Gestión de Secretos y API Keys en `jcc-home-server`

> **Fecha:** 2026-12-10  
> **Alcance:** Análisis y guía de referencia para `ai-server` y el resto de los proyectos en `jcc-home-server` (`model-bench`, `transcription-tools`, futuro `nccp-tools`) y la notebook (`admin-inspiron`).

---

## 1. Modelo de amenazas: por qué un `.env` no alcanza frente a agentes con shell

En `jcc-home-server` operan cuentas con fronteras estrictas ([plan.md](plan.md#L31-L34)):
- `jcc` — administración humana (`sudo`).
- `jcc-agent` — desarrollo asistido por agentes de IA (Orca, Codex, Claude Code, Antigravity) con acceso a filesystem y shell dentro de su usuario.
- `jcc-local-ai` (y en el futuro `nccp-tools`) — cuentas de runtime sin agentes, con home `0700`.

Al trabajar con agentes de IA que pueden ejecutar comandos de shell, leer archivos y enviar contexto a LLMs externos, es fundamental distinguir **prevención de accidentes** de **seguridad real**:

> **Regla de oro en Linux frente a agentes con shell:**  
> Si un secreto es accesible por el **mismo usuario Linux (`jcc-agent`)** sin contraseña humana interactiva, cualquier agente corriendo en `jcc-agent` puede leerlo —por error, al depurar o ante una *prompt injection*— sin importar dónde esté guardado:
> - En un archivo `.env` → `cat .env` o `grep`.
> - En `libsecret` (`secret-tool`) con el llavero desbloqueado → `secret-tool lookup ...`.
> - En `Infisical` con una *Machine Identity* legible por `jcc-agent` → `infisical secrets`.
> - Inyectado como variable de entorno en un subproceso del agente → `env` o `/proc/<pid>/environ`.

**Conclusión:** Quitar `.env` del repositorio evita **accidentes** (commitear secretos, que un indexador/grep los meta en el contexto del LLM), pero **la única frontera de seguridad real en Linux es la separación de UID/proceso** (cuentas separadas + brokers/proxies).

---

## 2. Comparativa de herramientas y patrones

| Opción | Qué resuelve bien | Contras y límites en `jcc-home-server` | Veredicto |
|---|---|---|---|
| **Archivos `0600` en cuenta aislada (`0700`)** | Simple, auditable, cero dependencias. Ya protege completamente a `jcc-local-ai` frente a `jcc-agent`. | El secreto queda en texto plano en disco dentro de la cuenta de runtime (aunque ilegible para `jcc-agent`). | **Base actual (Fase 1)** |
| **`libsecret-tools` (`secret-tool` / `gnome-keyring`)** | Muy cómodo en escritorio (se desbloquea automáticamente con el login gráfico del usuario). | **Inadecuado en servidor headless:** depende de D-Bus de escritorio/X11; para usarlo sin GUI suele obligar a desbloquear con clave vacía o script (perdiendo el cifrado real) y sigue siendo accesible para todo proceso del mismo UID. | **Usar solo en notebook (`admin-inspiron`), no en el servidor** |
| **`Infisical`** *(self-hosted o cloud)* | UI web centralizada para todos los proyectos, auditoría, rotación y *Machine Identities* separadas por cuenta (`jcc-local-ai` solo lee `ai-server/prod`; `nccp-tools` solo lo suyo; `jcc-agent` solo `dev` o nada). | **Pesado para self-hostear** en una sola máquina junto a LLMs: requiere **PostgreSQL + Redis + app Infisical** (~2–4 GB de RAM en práctica; 4 GB mín. recomendados) más backups y mantenimiento propio. *(Existe tier cloud gratuito).* | **Evaluar a futuro** si crece el número de apps/máquinas/personas (preferir cloud o nodo aparte) |
| **`systemd-creds` (`LoadCredentialEncrypted=`)** | Incluido en Ubuntu/systemd. **0 RAM extra y 0 daemons.** Cifra cada secreto en disco atado al host/TPM y lo entrega solo en memoria (`tmpfs`, `$CREDENTIALS_DIRECTORY`, `0400`) al servicio específico que lo declara. | Orientado a servicios `systemd` (ideal para daemons 24/7, menos práctico para scripts interactivos ad-hoc). | **Recomendado** para endurecer servicios de runtime (`jcc-local-ai`, `nccp-tools`) |
| **`SOPS + age`** | Permite versionar archivos cifrados en Git (claves visibles para diff, valores cifrados), 100% replicables y respaldables. La clave privada `age` vive solo en `jcc` y en la cuenta de runtime, nunca en `jcc-agent`. | Sin UI web ni rotación automática; requiere `sops exec-env` o descifrado controlado en el despliegue. | **Recomendado** si se quiere inventario centralizado de secretos en Git con costo operativo casi nulo |
| **Proxy / Broker en cuenta aislada** *(patrón `agent-gate`)* | **Única barrera real** cuando `jcc-agent` *necesita* consumir una API paga (OpenRouter, OpenAI, Anthropic, etc.) sin poder leer ni filtrar jamás la API key. | Aplica a protocolos HTTP/RPC (para CLIs no-HTTP como `git`/`gh`, se requiere un wrapper privilegiado acotado como `agent-gate`). | **Obligatorio** cuando `jcc-agent` necesite llamar APIs pagas |

---

## 3. Arquitectura recomendada en 3 capas

### Capa 1 — Claves de producción y runtime (`jcc-local-ai`, futuro `nccp-tools`, DBs de prod)
- **Regla estricta:** `jcc-agent` **nunca tiene acceso** (ni directo ni por proxy).
- El desarrollo y los tests en `jcc-agent` corren 100% offline o contra datos sintéticos/dummy.
- El despliegue y toda acción sobre producción se ejecutan de forma humana entrando a la cuenta de runtime (`jcc` → `local-ai` / `nccp-tools`) tras revisar y mergear el PR.
- **Almacenamiento:**
  - Hoy: `~/.config/<proyecto>/.env` (`0600`) dentro de home `0700`.
  - Endurecimiento futuro sin sumar RAM: migrar secretos de servicios `systemd` a **`systemd-creds`** (`LoadCredentialEncrypted=`) y, si se desea versionado/backup centralizado de secretos entre múltiples proyectos, combinar con **`SOPS + age`**.

### Capa 2 — APIs pagas que `jcc-agent` SÍ necesita invocar (patrón Proxy / Broker)
Cuando un flujo en `jcc-agent` necesite consumir una API externa paga (por ejemplo, `model-bench` ejecutando `bench judge` contra OpenRouter, Anthropic u OpenAI), la clave **nunca** debe vivir en `jcc-agent`. Se replica el patrón de `agent-gate` para tráfico HTTP:

```mermaid
flowchart LR
    AG["jcc-agent (agentes / model-bench)\n• Sin API keys reales\n• Apunta a 127.0.0.1:<puerto-broker>"]
    BR["Broker HTTP en cuenta aislada\n• Home 0700 (keys en 0600 o systemd-creds)\n• Inyecta Authorization: Bearer REAL\n• Allowlist de rutas y modelos\n• Rate limit + logs de gasto"]
    API["API externa paga\n(OpenRouter / OpenAI / Anthropic)\n• Key dedicada de lab con budget cap"]

    AG -->|"HTTP loopback (permitido en agent-guard.nft)\nkey dummy o token interno"| BR
    BR -->|"HTTPS + Bearer key real en tránsito"| API
```

Controles concretos del broker:
1. **Aislamiento de credenciales:** el broker corre bajo una cuenta Linux dedicada sin agentes (puede ser un reverse proxy liviano como Caddy/Nginx, LiteLLM, o `llama-swap` usando su bloque `peers` con `apiKey: ${env.OPENROUTER_API_KEY}`).
2. **Firewall local:** `/etc/agent-guard.nft` habilita desde `jcc-agent` únicamente el puerto de loopback del broker, manteniendo bloqueados el resto de los servicios locales y de Tailscale.
3. **Inyección en vuelo:** el broker agrega `Authorization: Bearer <key-real>` justo antes de salir a internet; la key jamás entra a variables de entorno, archivos ni ventana de contexto del agente.
4. **Contención de daños:**
   - *Allowlist* de endpoints y métodos (ej. solo `POST /v1/chat/completions`, bloqueando `DELETE`, billing o administración de claves).
   - *Allowlist* de modelos permitidos y *rate limit*.
   - **Doble red en el proveedor:** usar una API key dedicada de laboratorio con **tope de gasto (*budget cap*)** bajo en OpenRouter/OpenAI/Anthropic.
   - **Auditoría externa:** los logs de consumo se guardan fuera de `jcc-agent`.
5. **Acciones no-HTTP (Git, GitHub, deploys):** mantener el patrón de daemon/wrapper privilegiado con verbos acotados (`agent-gate`).

### Capa 3 — Desarrollo local en `jcc-agent` y cliente en la notebook (`admin-inspiron`)
- **En `jcc-agent`:**
  - Si un proyecto requiere levantar un servicio local de prueba (ej. una DB de desarrollo con datos ficticios), se puede usar un `.env` local ignorado por Git **únicamente con credenciales dummy/descartables** sin valor fuera del entorno de prueba.
  - Nunca colocar claves productivas ni API keys pagas en un `.env` dentro de `jcc-agent`.
- **En la notebook (`admin-inspiron`):**
  - Al ser un entorno de escritorio con login humano, sí conviene usar el llavero del sistema (**`libsecret` / `secret-tool`**) o un gestor de contraseñas para evitar dejar claves en claro en disco (ej. `LLAMA_SWAP_API_KEY` consumida por `transcription-tools` u OpenCode).

---

## 4. Aplicación concreta en `ai-server` (Fase 1)

### Por qué existen las dos claves de `.env.example`
1. **`LLAMA_SWAP_API_KEY`** (generada localmente con `openssl rand -hex 32`):
   - Aporta **defensa en profundidad** sobre `:8120` (además de UFW + Tailscale ACL) para impedir que cualquier proceso o equipo no autorizado use la GPU o descargue modelos.
   - Sigue el estándar `Authorization: Bearer <key>` que esperan Open WebUI, OpenCode, Claude Code y `transcription-tools`.
   - Deja preparada la puerta para emitir o rotar claves separadas si en el futuro se habilita algún acceso acotado.
2. **`WEBUI_SECRET_KEY`** (generada localmente con `openssl rand -hex 32`):
   - Secreto interno con el que Open WebUI firma los tokens de sesión (JWT) para no cerrar sesión tras reinicios del contenedor.

### Cómo se prueba `ai-server` sin `.env` en `jcc-agent`
- **Tests y validación estática en `jcc-agent`:**
  - `just test`, `just lint`, `just fmt-check` corren 100% offline sin `.env`.
  - `docker compose --env-file .env.example config --quiet` valida [compose.yaml](../compose.yaml) con placeholders.
  - `LLAMA_SWAP_API_KEY=dummy llama-swap -config llama-swap/config.yaml -validate` valida [llama-swap/config.yaml](../llama-swap/config.yaml) en memoria.
- **Prueba real del runtime (GPU + `:8120` + `:8130`):**
  - Se ejecuta siempre en **`jcc-local-ai`** (entrando como humano vía `local-ai`), con el archivo aislado `/home/jcc-local-ai/.config/ai-server/.env` (`0600`), tal como detalla [deploy-section-32.md](deploy-section-32.md).

---

## 5. Evolución futura sugerida (fuera del alcance de Fase 1)

1. **Al sumar `bench judge` con APIs pagas en `model-bench` (Fase 3):** levantar el primer **broker HTTP aislado** con key de OpenRouter limitada por *budget cap* para que `jcc-agent` corra evaluaciones sin conocer la clave.
2. **Al desplegar `nccp-tools` en producción:** estandarizar **`systemd-creds`** para servicios `systemd` y evaluar **`SOPS + age`** si se quiere un inventario cifrado único en un repo privado de infraestructura/ops.
3. **Solo si el ecosistema crece a múltiples hosts/operadores:** re-evaluar **Infisical** (cloud o en nodo dedicado) para rotación centralizada y UI web.
