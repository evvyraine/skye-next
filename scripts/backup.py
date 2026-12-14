"""Consistent local backup of the Skye database, media and sandbox workspaces."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
from pathlib import Path


def copy_tree(source: Path, target: Path) -> tuple[int, int]:
    if not source.is_dir():
        return 0, 0
    shutil.copytree(source, target, symlinks=True)
    count = 0
    size = 0
    for path in target.rglob("*"):
        if path.is_file() and not path.is_symlink():
            count += 1
            size += path.stat().st_size
    return count, size


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--sandbox", type=Path, required=True)
    parser.add_argument("--dest", type=Path, required=True)
    args = parser.parse_args()
    dest: Path = args.dest
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = args.data / "skye.db"
    if not db.is_file():
        raise SystemExit("Skye database is missing")
    target_db = dest / "skye.db"
    with (
        sqlite3.connect(f"file:{db.resolve()}?mode=ro", uri=True) as source,
        sqlite3.connect(target_db) as target,
    ):
        source.backup(target)
    with sqlite3.connect(target_db) as check:
        integrity = check.execute("PRAGMA integrity_check").fetchone()
        if integrity is None or integrity[0] != "ok":
            raise SystemExit("Backup database integrity check failed")
        quick = check.execute("PRAGMA quick_check").fetchone()
        if quick is None or quick[0] != "ok":
            raise SystemExit("Backup database quick check failed")
    files_count, files_bytes = copy_tree(args.data / "files", dest / "files")
    sandbox_count, sandbox_bytes = copy_tree(
        args.sandbox / "scopes", dest / "sandbox-scopes"
    )
    digest = hashlib.sha256(target_db.read_bytes()).hexdigest()
    manifest = {
        "database": "skye.db",
        "database_sha256": digest,
        "files_count": files_count,
        "files_bytes": files_bytes,
        "sandbox_count": sandbox_count,
        "sandbox_bytes": sandbox_bytes,
    }
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest))


if __name__ == "__main__":
    main()
