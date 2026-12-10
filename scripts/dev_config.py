#!/usr/bin/env python3
"""Genera una configuración temporal de llama-swap para desarrollo en jcc-agent.

Mantiene llama-swap/config.yaml como única fuente de verdad, ajustando solo:
- startPort (default 20001 para no colisionar con 10001 de jcc-local-ai)
- macros.models-mount (opcional, si se pasa --models-dir, p. ej. staging/)
"""

from __future__ import annotations

import argparse
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SOURCE = REPO_ROOT / "llama-swap" / "config.yaml"


def render_dev_config(
    source_path: Path,
    *,
    start_port: int = 20001,
    models_dir: Path | None = None,
) -> dict:
    raw = yaml.safe_load(source_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Configuración inválida en {source_path}")

    raw["startPort"] = start_port
    if models_dir is not None:
        macros = raw.setdefault("macros", {})
        if not isinstance(macros, dict):
            raise ValueError("La sección 'macros' debe ser un diccionario")
        macros["models-mount"] = f"{models_dir}:/data:ro"
    return raw


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Renderiza una configuración dev de llama-swap a partir de config.yaml."
    )
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--start-port", type=int, default=20001)
    parser.add_argument(
        "--models-dir",
        type=Path,
        default=None,
        help="Override de directorio montado en /data:ro (ej. /var/lib/ai-models/staging)",
    )
    args = parser.parse_args(argv)

    rendered = render_dev_config(
        args.source,
        start_port=args.start_port,
        models_dir=args.models_dir,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        yaml.safe_dump(rendered, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
