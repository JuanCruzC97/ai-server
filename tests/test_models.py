"""Tests unitarios offline para scripts/models.py."""

from __future__ import annotations

import hashlib
import json
import stat
from pathlib import Path

import pytest
import yaml

from scripts.models import (
    ChecksumMismatchError,
    ModelInUseError,
    ModelsError,
    ModelSpec,
    cmd_promote_local,
    cmd_prune,
    cmd_pull,
    cmd_status,
    find_referencing_slots,
    load_registry,
    main,
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def env_fixture(tmp_path: Path) -> dict[str, Path | bytes | str]:
    promoted = tmp_path / "promoted"
    staging = tmp_path / "staging"
    promoted.mkdir()
    staging.mkdir()

    payload_a = b"whisper-turbo-weights-payload"
    payload_b = b"unused-gguf-weights-payload"
    sha_a = _sha256_bytes(payload_a)
    sha_b = _sha256_bytes(payload_b)

    registry_path = tmp_path / "models-registry.yaml"
    registry_path.write_text(
        yaml.safe_dump(
            {
                "models": {
                    "whisper-turbo": {
                        "kind": "whisper",
                        "repo": "ggerganov/whisper.cpp",
                        "filename": "ggml-turbo.bin",
                        "revision": "abc123",
                        "relpath": "whisper/ggml-turbo.bin",
                        "sha256": sha_a,
                        "size_mb": 100,
                        "added_at": "2026-12-10",
                    },
                    "unused-llm": {
                        "kind": "gguf",
                        "repo": "example/llm-gguf",
                        "filename": "unused.gguf",
                        "revision": "def456",
                        "relpath": "gguf/unused.gguf",
                        "sha256": sha_b,
                        "size_mb": 200,
                        "added_at": "2026-12-10",
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    swap_config_path = tmp_path / "config.yaml"
    swap_config_path.write_text(
        yaml.safe_dump(
            {
                "macros": {
                    "whisper-cmd": "docker run --rm img -m /data/whisper/ggml-turbo.bin",
                },
                "models": {
                    "stt-fast": {
                        "cmd": "${whisper-cmd} --port ${PORT}",
                    },
                    "llm-notes": {
                        "cmd": "docker run --rm img -m /data/gguf/other.gguf",
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    return {
        "promoted": promoted,
        "staging": staging,
        "registry": registry_path,
        "swap_config": swap_config_path,
        "payload_a": payload_a,
        "payload_b": payload_b,
    }


def test_status_reports_present_evicted_and_mismatch(env_fixture: dict) -> None:
    promoted: Path = env_fixture["promoted"]
    registry: Path = env_fixture["registry"]
    swap_config: Path = env_fixture["swap_config"]
    payload_a: bytes = env_fixture["payload_a"]

    target_a = promoted / "whisper" / "ggml-turbo.bin"
    target_a.parent.mkdir(parents=True)
    target_a.write_bytes(payload_a)

    specs = load_registry(registry)
    rows = cmd_status(specs, promoted, swap_config, verify=True)
    by_id = {r["id"]: r for r in rows}

    assert by_id["whisper-turbo"]["state"] == "present"
    assert by_id["whisper-turbo"]["slots"] == ["stt-fast"]
    assert by_id["unused-llm"]["state"] == "evicted"
    assert by_id["unused-llm"]["slots"] == []

    # Corromper archivo en disco y verificar detección con --verify
    target_a.write_bytes(b"corrupted-bytes")
    rows_bad = cmd_status(specs, promoted, swap_config, verify=True)
    by_id_bad = {r["id"]: r for r in rows_bad}
    assert by_id_bad["whisper-turbo"]["state"] == "checksum_mismatch"


def test_pull_verifies_sha256_and_sets_permissions(env_fixture: dict) -> None:
    promoted: Path = env_fixture["promoted"]
    registry: Path = env_fixture["registry"]
    payload_b: bytes = env_fixture["payload_b"]
    specs = load_registry(registry)

    def fake_downloader(spec: ModelSpec, dest_dir: Path) -> Path:
        out = dest_dir / spec.filename
        out.write_bytes(payload_b)
        return out

    installed = cmd_pull(specs, "unused-llm", promoted, downloader=fake_downloader)
    assert installed == promoted / "gguf" / "unused.gguf"
    assert installed.read_bytes() == payload_b
    assert stat.S_IMODE(installed.stat().st_mode) == 0o640

    # Idempotente si ya existe con sha256 válido (no vuelve a invocar downloader)
    called = False

    def should_not_be_called(spec: ModelSpec, dest_dir: Path) -> Path:
        nonlocal called
        called = True
        raise AssertionError("No debería descargar de nuevo")

    installed_again = cmd_pull(specs, "unused-llm", promoted, downloader=should_not_be_called)
    assert installed_again == installed
    assert not called


def test_pull_rejects_corrupted_download_without_leaving_file(env_fixture: dict) -> None:
    promoted: Path = env_fixture["promoted"]
    registry: Path = env_fixture["registry"]
    specs = load_registry(registry)

    def bad_downloader(spec: ModelSpec, dest_dir: Path) -> Path:
        out = dest_dir / spec.filename
        out.write_bytes(b"tampered-payload")
        return out

    with pytest.raises(ChecksumMismatchError):
        cmd_pull(specs, "unused-llm", promoted, downloader=bad_downloader)

    assert not (promoted / "gguf" / "unused.gguf").exists()
    assert list((promoted / "gguf").iterdir()) == []


def test_promote_local_accepts_valid_and_rejects_tampered(env_fixture: dict) -> None:
    promoted: Path = env_fixture["promoted"]
    staging: Path = env_fixture["staging"]
    registry: Path = env_fixture["registry"]
    payload_a: bytes = env_fixture["payload_a"]
    specs = load_registry(registry)

    staged = staging / "whisper" / "ggml-turbo.bin"
    staged.parent.mkdir(parents=True)
    staged.write_bytes(b"tampered-by-staging")

    with pytest.raises(ChecksumMismatchError):
        cmd_promote_local(specs, "whisper-turbo", promoted, staging)
    assert not (promoted / "whisper" / "ggml-turbo.bin").exists()

    staged.write_bytes(payload_a)
    installed = cmd_promote_local(specs, "whisper-turbo", promoted, staging)
    assert installed.read_bytes() == payload_a
    assert stat.S_IMODE(installed.stat().st_mode) == 0o640


def test_prune_blocks_model_in_use_and_deletes_unused(env_fixture: dict) -> None:
    promoted: Path = env_fixture["promoted"]
    registry: Path = env_fixture["registry"]
    swap_config: Path = env_fixture["swap_config"]
    payload_a: bytes = env_fixture["payload_a"]
    payload_b: bytes = env_fixture["payload_b"]
    specs = load_registry(registry)

    file_a = promoted / "whisper" / "ggml-turbo.bin"
    file_a.parent.mkdir(parents=True)
    file_a.write_bytes(payload_a)

    file_b = promoted / "gguf" / "unused.gguf"
    file_b.parent.mkdir(parents=True)
    file_b.write_bytes(payload_b)

    # Bloqueado porque stt-fast lo referencia (incluso vía macro)
    with pytest.raises(ModelInUseError, match="stt-fast"):
        cmd_prune(specs, "whisper-turbo", promoted, swap_config)
    assert file_a.exists()

    # Permitido para unused-llm y conserva la entrada en el registry
    assert cmd_prune(specs, "unused-llm", promoted, swap_config) is True
    assert not file_b.exists()
    assert "unused-llm" in load_registry(registry)

    # Segunda invocación es idempotente
    assert cmd_prune(specs, "unused-llm", promoted, swap_config) is False


def test_registry_rejects_path_traversal(tmp_path: Path) -> None:
    bad_reg = tmp_path / "bad.yaml"
    bad_reg.write_text(
        yaml.safe_dump(
            {
                "models": {
                    "evil": {
                        "kind": "gguf",
                        "repo": "a/b",
                        "filename": "x.gguf",
                        "revision": "123",
                        "relpath": "../escape.gguf",
                        "sha256": "0" * 64,
                        "size_mb": 10,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ModelsError, match="inseguro"):
        load_registry(bad_reg)


def test_cli_status_json_and_exit_codes(
    env_fixture: dict, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(
        [
            "--registry",
            str(env_fixture["registry"]),
            "--swap-config",
            str(env_fixture["swap_config"]),
            "--models-dir",
            str(env_fixture["promoted"]),
            "status",
            "--json",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert {row["id"] for row in out} == {"whisper-turbo", "unused-llm"}


def test_real_repo_registry_and_swap_config_are_consistent() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    specs = load_registry(repo_root / "models-registry.yaml")
    swap_cfg_path = repo_root / "llama-swap" / "config.yaml"

    assert {
        "whisper-large-v3-turbo",
        "whisper-large-v3",
        "silero-vad-v5.1.2",
        "qwen3-4b-q4-k-m",
    }.issubset(specs.keys())

    assert find_referencing_slots(swap_cfg_path, specs["whisper-large-v3-turbo"]) == ["stt-fast"]
    assert find_referencing_slots(swap_cfg_path, specs["whisper-large-v3"]) == ["stt-quality"]
    assert find_referencing_slots(swap_cfg_path, specs["silero-vad-v5.1.2"]) == [
        "stt-fast",
        "stt-quality",
    ]
    assert find_referencing_slots(swap_cfg_path, specs["qwen3-4b-q4-k-m"]) == ["llm-notes"]

    raw_swap = yaml.safe_load(swap_cfg_path.read_text(encoding="utf-8"))
    defined_models = set(raw_swap["models"].keys())
    groups = raw_swap["routing"]["router"]["settings"]["groups"]
    for group_name, group_cfg in groups.items():
        for member in group_cfg["members"]:
            assert member in defined_models, (
                f"Grupo {group_name} referencia modelo inexistente {member}"
            )
