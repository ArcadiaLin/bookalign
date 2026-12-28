"""Inspect Bookalign runtime availability without mutating project state."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
from pathlib import Path
import sys

from _bootstrap import ensure_skill_root


def _model_candidates(explicit: Path | None) -> list[Path]:
    if explicit is not None:
        return [explicit.expanduser().resolve()]
    home = Path.home()
    hub = Path(os.environ.get("HF_HOME", home / ".cache/huggingface")) / "hub"
    snapshots = hub / "models--sentence-transformers--LaBSE" / "snapshots"
    return [home / "models/LaBSE", *sorted(snapshots.glob("*"))]


def _module_status(name: str) -> dict[str, object]:
    spec = importlib.util.find_spec(name)
    return {
        "name": name,
        "available": spec is not None,
        "origin": None if spec is None else spec.origin,
    }


def _torch_status() -> dict[str, object]:
    status = _module_status("torch")
    if not status["available"]:
        status["cuda_built"] = False
        status["cuda_available"] = False
        status["device_count"] = 0
        return status

    try:
        import torch
    except Exception as exc:  # pragma: no cover - defensive reporting
        status["available"] = False
        status["error"] = type(exc).__name__
        status["cuda_built"] = False
        status["cuda_available"] = False
        status["device_count"] = 0
        return status

    status["cuda_built"] = bool(torch.backends.cuda.is_built())
    status["cuda_version"] = torch.version.cuda
    status["cuda_available"] = bool(torch.cuda.is_available())
    status["device_count"] = int(torch.cuda.device_count()) if status["cuda_available"] else 0
    status["cuda_devices"] = [
        torch.cuda.get_device_name(index)
        for index in range(status["device_count"])
    ]
    return status


def _model_candidate_status(path: Path) -> dict[str, object]:
    config_path = path / "config.json"
    modules_path = path / "modules.json"
    weights = ("model.safetensors", "pytorch_model.bin",
               "model.safetensors.index.json", "pytorch_model.bin.index.json")
    sentence_transformers_ready = (
        config_path.is_file() and modules_path.is_file() and any((path / item).is_file() for item in weights)
    )
    return {
        "path": str(path),
        "exists": path.exists(),
        "is_dir": path.is_dir(),
        "sentence_transformers_ready": sentence_transformers_ready,
    }


def inspect_environment(*, core_only: bool = False, model_path: Path | None = None) -> dict[str, object]:
    skill_root = ensure_skill_root()
    vendor_root = skill_root / "vendor" / "bertalign"
    core = [_module_status(name) for name in ("ebooklib", "lxml", "pysbd")]
    ready = sys.version_info >= (3, 12) and all(m["available"] for m in core)
    optional = [] if core_only else [_module_status(name) for name in (
        "numpy", "faiss", "numba", "googletrans", "sentence_transformers", "sentence_splitter",
    )]
    torch_status = {"checked": False} if core_only else {**_torch_status(), "checked": True}
    candidates = [] if core_only else [_model_candidate_status(p) for p in _model_candidates(model_path)]
    preferred = next((c["path"] for c in candidates if c["sentence_transformers_ready"]), None)
    dependencies = bool(vendor_root.is_dir() and torch_status.get("available")
                        and all(m["available"] for m in optional))
    backend, model, device = "missing_core", None, None
    if ready:
        backend, device = "length-rules", "cpu"
        if dependencies and preferred:
            device = "cuda" if torch_status["cuda_available"] else "cpu"
            backend, model = f"local_{device}", preferred

    return {
        "skill_root": str(skill_root),
        "python": {
            "executable": sys.executable,
            "version": platform.python_version(),
        },
        "vendor": {
            "bertalign_root": str(vendor_root),
            "exists": vendor_root.exists(),
        },
        "core_modules": core,
        "offline_ready": ready,
        "optional_align_modules": optional,
        "local_align_dependencies_ready": dependencies,
        "local_model_candidates": candidates,
        "local_model_ready": bool(preferred),
        "preferred_local_model": preferred,
        "torch": torch_status,
        "hf_token_present": bool(os.environ.get("HF_TOKEN")),
        "recommended_backend": backend,
        "recommended_model_name": model,
        "recommended_device": device,
        "proxy_env": {
            key: True
            for key in ("HF_ENDPOINT", "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
            if os.environ.get(key)
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect Bookalign runtime availability.")
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON only.",
    )
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--core-only", action="store_true", help="Skip Torch, CUDA and local model checks.")
    checks.add_argument("--model-path", type=Path, help="Inspect a local LaBSE folder without loading it.")
    args = parser.parse_args()
    report = inspect_environment(core_only=args.core_only, model_path=args.model_path)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not args.json and not report["offline_ready"]:
        print("Offline alignment requires Python 3.12+, ebooklib, lxml and pysbd.")


if __name__ == "__main__":
    main()
