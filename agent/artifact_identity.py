"""Identity checks for the frozen research service adapter."""
from hashlib import file_digest
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = json.loads((ROOT / "shared/reference-model.json").read_text(encoding="utf-8"))
REFERENCE_ADAPTER = Path(REFERENCE["checkpoint"])
REFERENCE_SHA256 = REFERENCE["adapter_sha256"]


def sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def reference_identity() -> dict[str, str]:
    path = (ROOT / REFERENCE_ADAPTER).resolve(strict=True)
    if path != ROOT / REFERENCE_ADAPTER or not (path / "adapter_config.json").is_file():
        raise ValueError("Reference adapter directory or configuration is invalid")
    digest = sha256(path / "adapter_model.safetensors")
    if digest != REFERENCE_SHA256:
        raise ValueError("Reference adapter SHA-256 does not match the pinned artifact")
    config_digest = sha256(path / "adapter_config.json")
    if config_digest != REFERENCE["config_sha256"]:
        raise ValueError("Reference adapter configuration SHA-256 does not match the pinned artifact")
    return {"base_model": REFERENCE["base_model"], "checkpoint": REFERENCE_ADAPTER.as_posix(),
            "adapter_sha256": digest}
