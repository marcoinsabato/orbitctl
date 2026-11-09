"""I dati di un sito dal vecchio server, come tar su stdout. Gira lì, come root, mandato da orbit:
python3 - <cartella del sito> [--down <utente> <php>] [--mysql <database>] < old_export.py

Nel tar: .env, una copia coerente di ogni database/*.sqlite (backup di SQLite, non il file
mentre è in uso), il dump MySQL compresso (database/mysql.sql.gz), storage/app e i percorsi in più
di MIGRATE_PATHS (--path, --exclude). Niente link simbolici. Deve funzionare con Python 3.10."""
from __future__ import annotations

import glob
import gzip
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile


def _excluded(rel: str, exclude: list[str]) -> bool:
    return any(rel == e or rel.startswith(e + "/") for e in exclude)


def add_tree(tar: tarfile.TarFile, app: str, rel: str, exclude: list[str] = ()) -> None:
    top = os.path.join(app, rel)
    if os.path.isfile(top) and not os.path.islink(top):
        tar.add(top, arcname=rel, recursive=False)
        return
    for root, dirs, files in os.walk(top):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))
                   and not _excluded(os.path.relpath(os.path.join(root, d), app), exclude)]
        for name in files:
            path = os.path.join(root, name)
            if os.path.isfile(path) and not os.path.islink(path) and not _excluded(os.path.relpath(path, app), exclude):
                tar.add(path, arcname=os.path.relpath(path, app), recursive=False)


def _values(argv: list[str], flag: str) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == flag]


def main(argv: list[str]) -> int:
    app = argv[0]
    if "--down" in argv:
        i = argv.index("--down")
        user, php = argv[i + 1], argv[i + 2]
        subprocess.run(["sudo", "-u", user, "-H", f"php{php}", "artisan", "down"], cwd=app, check=True,
                       stdout=sys.stderr)
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar:
        env = os.path.join(app, ".env")
        if os.path.isfile(env):
            tar.add(env, arcname=".env")
        for path in sorted(glob.glob(os.path.join(app, "database", "*.sqlite"))):
            copy = os.path.join(tmp, os.path.basename(path))
            src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            dst = sqlite3.connect(copy)
            with dst:
                src.backup(dst)
            src.close()
            dst.close()
            tar.add(copy, arcname=f"database/{os.path.basename(path)}")
        if "--mysql" in argv:
            # come root con auth_socket; --single-transaction: il sito resta acceso durante il dump
            name = argv[argv.index("--mysql") + 1]
            dump = os.path.join(tmp, "mysql.sql.gz")
            proc = subprocess.Popen(["mysqldump", "--single-transaction", "--quick", "--routines", "--triggers",
                                     "--events", "--no-tablespaces", "--set-gtid-purged=OFF",
                                     "--default-character-set=utf8mb4", name],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            with gzip.open(dump, "wb") as gz:
                shutil.copyfileobj(proc.stdout, gz, 1 << 20)
            err = proc.stderr.read().decode()
            if proc.wait() != 0:
                sys.stderr.write(f"mysqldump {name} fallito: {err}")
                return 1
            tar.add(dump, arcname="database/mysql.sql.gz")
        add_tree(tar, app, "storage/app")
        exclude = _values(argv, "--exclude")
        for rel in _values(argv, "--path"):
            add_tree(tar, app, rel, exclude)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
