"""Tests unitarios offline para scripts/dev_config.py."""

from __future__ import annotations

from pathlib import Path

import yaml

from scripts.dev_config import main, render_dev_config


def test_render_dev_config_updates_start_port_and_preserves_models() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    source = repo_root / "llama-swap" / "config.yaml"

    rendered = render_dev_config(source, start_port=20001)
    assert rendered["startPort"] == 20001
    assert rendered["macros"]["models-mount"] == "/var/lib/ai-models/promoted:/data:ro"
    assert {"stt-fast", "llm-notes", "stt-quality"}.issubset(rendered["models"].keys())


def test_render_dev_config_overrides_models_dir(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    source = repo_root / "llama-swap" / "config.yaml"
    out_file = tmp_path / "dev-swap.yaml"

    rc = main(
        [
            "--source",
            str(source),
            "--output",
            str(out_file),
            "--start-port",
            "21001",
            "--models-dir",
            "/var/lib/ai-models/staging",
        ]
    )
    assert rc == 0
    parsed = yaml.safe_load(out_file.read_text(encoding="utf-8"))
    assert parsed["startPort"] == 21001
    assert parsed["macros"]["models-mount"] == "/var/lib/ai-models/staging:/data:ro"
