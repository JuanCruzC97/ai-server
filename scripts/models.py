#!/usr/bin/env python3
"""Gestión reproducible de pesos de modelos para ai-server.

Subcomandos:
  - status [--verify] [--json]
  - pull <model_id> [--force]
  - promote-local <model_id> [--force]
  - prune <model_id>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REGISTRY = REPO_ROOT / "models-registry.yaml"
DEFAULT_SWAP_CONFIG = REPO_ROOT / "llama-swap" / "config.yaml"
DEFAULT_MODELS_DIR = Path("/var/lib/ai-models/promoted")
DEFAULT_STAGING_DIR = Path("/var/lib/ai-models/staging")

CHUNK_SIZE = 4 * 1024 * 1024  # 4 MiB
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ALLOWED_KINDS = {"whisper", "gguf", "hf", "parakeet"}


class ModelsError(Exception):
    """Error controlado del CLI de modelos."""


class ChecksumMismatchError(ModelsError):
    """El sha256 real no coincide con el declarado en models-registry.yaml."""


class ModelInUseError(ModelsError):
    """No se puede borrar un modelo referenciado por llama-swap/config.yaml."""


@dataclass(frozen=True)
class ModelSpec:
    model_id: str
    kind: str
    repo: str
    filename: str
    revision: str
    relpath: str
    sha256: str
    size_mb: int
    added_at: str
    notes: str = ""


def _validate_relpath(relpath: str) -> Path:
    if not isinstance(relpath, str) or not relpath.strip():
        raise ModelsError("relpath debe ser un string no vacío")
    path = Path(relpath)
    if path.is_absolute() or ".." in path.parts:
        raise ModelsError(f"relpath inseguro (debe ser relativo sin '..'): {relpath!r}")
    return path


def resolve_under(base_dir: Path, relpath: str) -> Path:
    rel = _validate_relpath(relpath)
    base_resolved = base_dir.resolve()
    target = (base_resolved / rel).resolve()
    try:
        target.relative_to(base_resolved)
    except ValueError as exc:
        raise ModelsError(f"relpath {relpath!r} escapa de {base_dir}") from exc
    return target


def load_registry(registry_path: Path) -> dict[str, ModelSpec]:
    if not registry_path.is_file():
        raise ModelsError(f"No se encontró models-registry.yaml en {registry_path}")
    raw = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("models"), dict):
        raise ModelsError(f"Formato inválido en {registry_path}: se esperaba clave raíz 'models'")

    specs: dict[str, ModelSpec] = {}
    for model_id, entry in raw["models"].items():
        if not isinstance(entry, dict):
            raise ModelsError(f"Entrada inválida para modelo {model_id!r}")
        required = ("kind", "repo", "filename", "revision", "relpath", "sha256", "size_mb")
        missing = [k for k in required if k not in entry or entry[k] in (None, "")]
        if missing:
            raise ModelsError(f"Modelo {model_id!r} sin campos obligatorios: {', '.join(missing)}")

        kind = str(entry["kind"])
        if kind not in ALLOWED_KINDS:
            raise ModelsError(
                f"Modelo {model_id!r} tiene kind inválido {kind!r} "
                f"(válidos: {sorted(ALLOWED_KINDS)})"
            )

        sha256 = str(entry["sha256"]).strip().lower()
        if not SHA256_RE.match(sha256):
            raise ModelsError(f"Modelo {model_id!r} tiene sha256 inválido: {entry['sha256']!r}")

        relpath = str(entry["relpath"]).strip()
        _validate_relpath(relpath)

        size_mb = int(entry["size_mb"])
        if size_mb <= 0:
            raise ModelsError(f"Modelo {model_id!r} debe tener size_mb > 0")

        specs[str(model_id)] = ModelSpec(
            model_id=str(model_id),
            kind=kind,
            repo=str(entry["repo"]).strip(),
            filename=str(entry["filename"]).strip(),
            revision=str(entry["revision"]).strip(),
            relpath=relpath,
            sha256=sha256,
            size_mb=size_mb,
            added_at=str(entry.get("added_at", "")),
            notes=str(entry.get("notes", "")),
        )
    return specs


def compute_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_and_hash(src: Path, dst: Path) -> str:
    digest = hashlib.sha256()
    with src.open("rb") as rf, dst.open("wb") as wf:
        while chunk := rf.read(CHUNK_SIZE):
            digest.update(chunk)
            wf.write(chunk)
    return digest.hexdigest()


def _install_verified_file(src: Path, dst: Path, expected_sha256: str) -> Path:
    """Copia `src` a un temporal junto a `dst`, valida sha256 y reemplaza atómicamente."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=dst.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        actual = _copy_and_hash(src, tmp_path)
        if actual != expected_sha256:
            raise ChecksumMismatchError(
                f"Checksum sha256 inválido para {dst.name}: esperado {expected_sha256}, "
                f"obtenido {actual}"
            )
        os.chmod(tmp_path, 0o640)
        os.replace(tmp_path, dst)
        return dst
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _iter_strings(obj: Any) -> list[str]:
    found: list[str] = []
    if isinstance(obj, str):
        found.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            found.extend(_iter_strings(v))
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_iter_strings(item))
    return found


def find_referencing_slots(swap_config_path: Path, spec: ModelSpec) -> list[str]:
    """Devuelve los slots activos de llama-swap/config.yaml que referencian `spec.relpath`."""
    if not swap_config_path.is_file():
        raise ModelsError(f"No se encontró llama-swap config en {swap_config_path}")
    raw = yaml.safe_load(swap_config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ModelsError(f"Formato inválido en {swap_config_path}")

    macros = raw.get("macros") or {}
    macros_with_relpath: set[str] = set()
    if isinstance(macros, dict):
        for macro_name, macro_val in macros.items():
            if any(spec.relpath in text for text in _iter_strings(macro_val)):
                macros_with_relpath.add(str(macro_name))

    models_cfg = raw.get("models") or {}
    if not isinstance(models_cfg, dict):
        return []

    referencing: list[str] = []
    for slot_name, slot_cfg in models_cfg.items():
        strings = _iter_strings(slot_cfg)
        direct_hit = any(spec.relpath in text for text in strings)
        macro_hit = any(f"${{{m}}}" in text for m in macros_with_relpath for text in strings)
        if direct_hit or macro_hit:
            referencing.append(str(slot_name))
    return sorted(referencing)


def _default_hf_download(spec: ModelSpec, dest_dir: Path) -> Path:
    from huggingface_hub import hf_hub_download

    downloaded = hf_hub_download(
        repo_id=spec.repo,
        filename=spec.filename,
        revision=spec.revision,
        local_dir=str(dest_dir),
    )
    return Path(downloaded)


def cmd_status(
    specs: dict[str, ModelSpec],
    models_dir: Path,
    swap_config_path: Path,
    *,
    verify: bool = False,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    has_swap_config = swap_config_path.is_file()
    for spec in specs.values():
        dst = resolve_under(models_dir, spec.relpath)
        slots = find_referencing_slots(swap_config_path, spec) if has_swap_config else []
        if dst.is_file():
            actual_bytes = dst.stat().st_size
            actual_mb = round(actual_bytes / (1024 * 1024), 1)
            state = "present"
            if verify:
                actual_sha = compute_sha256(dst)
                if actual_sha != spec.sha256:
                    state = "checksum_mismatch"
        else:
            actual_mb = 0.0
            state = "evicted"
        rows.append(
            {
                "id": spec.model_id,
                "kind": spec.kind,
                "state": state,
                "actual_mb": actual_mb,
                "expected_mb": spec.size_mb,
                "slots": slots,
                "relpath": spec.relpath,
            }
        )
    return rows


def cmd_pull(
    specs: dict[str, ModelSpec],
    model_id: str,
    models_dir: Path,
    *,
    force: bool = False,
    downloader: Callable[[ModelSpec, Path], Path] = _default_hf_download,
) -> Path:
    spec = _get_spec(specs, model_id)
    dst = resolve_under(models_dir, spec.relpath)
    if dst.is_file() and not force:
        if compute_sha256(dst) == spec.sha256:
            return dst
        raise ChecksumMismatchError(
            f"{dst} ya existe pero su sha256 no coincide con el registry; "
            "usá --force para reemplazar"
        )

    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=f".pull-{model_id}-", dir=dst.parent))
    try:
        downloaded_path = downloader(spec, tmp_dir)
        if not downloaded_path.is_file():
            raise ModelsError(f"La descarga no produjo archivo en {downloaded_path}")
        return _install_verified_file(downloaded_path, dst, spec.sha256)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def cmd_promote_local(
    specs: dict[str, ModelSpec],
    model_id: str,
    models_dir: Path,
    staging_dir: Path,
    *,
    force: bool = False,
) -> Path:
    spec = _get_spec(specs, model_id)
    src = resolve_under(staging_dir, spec.relpath)
    if not src.is_file():
        raise ModelsError(f"No existe el archivo en staging: {src}")

    dst = resolve_under(models_dir, spec.relpath)
    if dst.is_file() and not force:
        if compute_sha256(dst) == spec.sha256:
            return dst
        raise ChecksumMismatchError(
            f"{dst} ya existe pero su sha256 no coincide con el registry; "
            "usá --force para reemplazar"
        )

    return _install_verified_file(src, dst, spec.sha256)


def cmd_prune(
    specs: dict[str, ModelSpec],
    model_id: str,
    models_dir: Path,
    swap_config_path: Path,
) -> bool:
    """Elimina el archivo en disco si ningún slot activo lo referencia.

    Devuelve True si borró un archivo, False si ya estaba evicted.
    """
    spec = _get_spec(specs, model_id)
    slots = find_referencing_slots(swap_config_path, spec)
    if slots:
        raise ModelInUseError(
            f"No se puede hacer prune de {model_id!r}: está en uso por los slots "
            f"{', '.join(slots)} en {swap_config_path}"
        )

    dst = resolve_under(models_dir, spec.relpath)
    if not dst.exists():
        return False
    dst.unlink()
    return True


def _get_spec(specs: dict[str, ModelSpec], model_id: str) -> ModelSpec:
    if model_id not in specs:
        known = ", ".join(sorted(specs))
        raise ModelsError(f"Modelo desconocido {model_id!r}. Registrados: {known}")
    return specs[model_id]


def _format_status_table(rows: list[dict[str, Any]]) -> str:
    headers = ("ID", "KIND", "STATE", "DISK (MB)", "SLOTS", "RELPATH")
    table_rows = []
    for r in rows:
        disk_col = (
            f"{r['actual_mb']:.1f}/{r['expected_mb']}"
            if r["state"] != "evicted"
            else f"0/{r['expected_mb']}"
        )
        table_rows.append(
            (
                r["id"],
                r["kind"],
                r["state"],
                disk_col,
                ",".join(r["slots"]) if r["slots"] else "-",
                r["relpath"],
            )
        )
    widths = [
        max(len(headers[i]), *(len(row[i]) for row in table_rows))
        if table_rows
        else len(headers[i])
        for i in range(len(headers))
    ]
    lines = [
        "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)),
        "  ".join("-" * widths[i] for i in range(len(headers))),
    ]
    for row in table_rows:
        lines.append("  ".join(row[i].ljust(widths[i]) for i in range(len(headers))))
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="models.py",
        description="Gestiona los modelos declarados en models-registry.yaml.",
    )
    parser.add_argument(
        "--registry",
        type=Path,
        default=Path(os.environ.get("AI_SERVER_REGISTRY", str(DEFAULT_REGISTRY))),
        help="Ruta a models-registry.yaml",
    )
    parser.add_argument(
        "--swap-config",
        type=Path,
        default=Path(os.environ.get("AI_SERVER_SWAP_CONFIG", str(DEFAULT_SWAP_CONFIG))),
        help="Ruta a llama-swap/config.yaml",
    )
    parser.add_argument(
        "--models-dir",
        type=Path,
        default=Path(os.environ.get("MODELS_DIR", str(DEFAULT_MODELS_DIR))),
        help="Directorio promoted de modelos",
    )
    parser.add_argument(
        "--staging-dir",
        type=Path,
        default=Path(os.environ.get("STAGING_DIR", str(DEFAULT_STAGING_DIR))),
        help="Directorio staging compartido con model-bench",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Cruza el registry contra disco")
    p_status.add_argument(
        "--verify", action="store_true", help="Recalcula sha256 de archivos presentes"
    )
    p_status.add_argument("--json", action="store_true", help="Emite salida en formato JSON")

    p_pull = sub.add_parser("pull", help="Descarga un modelo desde Hugging Face y verifica sha256")
    p_pull.add_argument("model_id")
    p_pull.add_argument(
        "--force", action="store_true", help="Re-descarga aunque ya exista en disco"
    )

    p_promote = sub.add_parser(
        "promote-local",
        help="Copia un modelo desde staging verificando su sha256 contra el registry",
    )
    p_promote.add_argument("model_id")
    p_promote.add_argument(
        "--force", action="store_true", help="Sobrescribe aunque ya exista en disco"
    )

    p_prune = sub.add_parser(
        "prune",
        help="Borra un modelo del disco si ningún slot activo de llama-swap lo referencia",
    )
    p_prune.add_argument("model_id")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        specs = load_registry(args.registry)
        if args.command == "status":
            rows = cmd_status(specs, args.models_dir, args.swap_config, verify=args.verify)
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                print(_format_status_table(rows))
            if any(r["state"] == "checksum_mismatch" for r in rows):
                return 2
            return 0

        if args.command == "pull":
            dst = cmd_pull(specs, args.model_id, args.models_dir, force=args.force)
            print(f"OK pull: {args.model_id} -> {dst}")
            return 0

        if args.command == "promote-local":
            dst = cmd_promote_local(
                specs, args.model_id, args.models_dir, args.staging_dir, force=args.force
            )
            print(f"OK promote-local: {args.model_id} -> {dst}")
            return 0

        if args.command == "prune":
            deleted = cmd_prune(specs, args.model_id, args.models_dir, args.swap_config)
            if deleted:
                print(
                    f"OK prune: eliminado {args.model_id} del disco "
                    "(entrada conservada en registry)"
                )
            else:
                print(f"OK prune: {args.model_id} ya estaba evicted")
            return 0

        parser.error(f"Comando no soportado: {args.command}")
    except ModelsError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
