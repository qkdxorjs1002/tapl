"""Provision the optional local search runtime from the installer's Python."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from . import config, embedding_model, embeddings


def check_dependencies() -> None:
    # Distribution metadata alone cannot detect a missing native library.
    import numpy
    import onnxruntime
    import tokenizers

    with closing(sqlite3.connect(":memory:")) as conn:
        embeddings._load_vec(conn)
        conn.execute("SELECT vec_version()").fetchone()


def prepare_model(*, config_path: str | None = None, workspace: Path | None = None) -> None:
    model = config.load(config_path, start=workspace).search.model
    embedding_model.model_files(model, embedding_model.cache_root())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-deps", action="store_true")
    args = parser.parse_args(argv)
    try:
        check_dependencies()
    except Exception:
        if not args.check_deps:
            print("Semantic search dependencies are unavailable.", file=sys.stderr)
        return 2
    if not args.check_deps:
        try:
            prepare_model()
        except Exception:
            print("Could not verify the selected semantic model. Text search remains available.", file=sys.stderr)
            return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
