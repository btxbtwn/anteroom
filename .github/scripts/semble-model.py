#!/usr/bin/env python3
"""Prepare the pinned Semble embedding model cache for backend CI.

Semble/model2vec otherwise resolves the mutable ``main`` revision of
``minishlab/potion-code-16M-v2`` from the Hugging Face Hub, and shared CI
runner IPs get rate-limited. Backend jobs restore the Hugging Face cache under
a key containing the immutable commit below, download that commit only on a
cache miss, and run catalog tests against the cached snapshot offline.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

MODEL_ID = "minishlab/potion-code-16M-v2"
# Immutable Hugging Face commit for minishlab/potion-code-16M-v2.
MODEL_REVISION = "e9d2a44ca6a05ac6685f3b23709ea57eb7352d5b"
# Bump when the cached file set or cache layout changes.
CACHE_KEY_PREFIX = "semble-model-v1"
CACHE_MODEL_SLUG = MODEL_ID.replace("/", "-")
REQUIRED_FILES = ("config.json", "model.safetensors", "tokenizer.json")
ALLOW_PATTERNS = [*REQUIRED_FILES, "README.md"]


def cache_dir() -> Path:
    from huggingface_hub.constants import HF_HUB_CACHE

    return Path(HF_HUB_CACHE)


def snapshot_dir(cache: Path | None = None) -> Path:
    normalized = MODEL_ID.replace("/", "--")
    base = Path(cache) if cache is not None else cache_dir()
    return base / f"models--{normalized}" / "snapshots" / MODEL_REVISION


def is_complete(path: Path) -> bool:
    return all((path / name).is_file() for name in REQUIRED_FILES)


def download(cache: Path | None = None) -> Path:
    """Return the pinned snapshot, downloading it from the Hub only if missing."""
    target = snapshot_dir(cache)
    if is_complete(target):
        return target

    from huggingface_hub import snapshot_download

    kwargs = {"cache_dir": str(Path(cache))} if cache is not None else {}
    snapshot = Path(
        snapshot_download(
            MODEL_ID,
            repo_type="model",
            revision=MODEL_REVISION,
            allow_patterns=ALLOW_PATTERNS,
            **kwargs,
        )
    )
    if not is_complete(snapshot):
        raise RuntimeError(f"model snapshot at {snapshot} is missing required files")
    return snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--download",
        action="store_true",
        help="Return the pinned snapshot, downloading it from the Hub only if it is missing.",
    )
    mode.add_argument(
        "--resolve",
        action="store_true",
        help="Print the cached pinned snapshot path without contacting the Hub; fail if missing.",
    )
    args = parser.parse_args(argv)

    if args.download:
        path = download()
    else:
        path = snapshot_dir()
        if not is_complete(path):
            print(
                f"Pinned Semble model revision {MODEL_REVISION} is missing from {path}; "
                "restore or download the model cache first.",
                file=sys.stderr,
            )
            return 1

    print(path.resolve() if path.exists() else path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
