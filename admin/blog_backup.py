"""Create verified, rotating local snapshots after an editor save."""

import fcntl
import hashlib
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESTINATION = Path.home() / "Documents/Codex/2026-11-24/bu/outputs/甘栗大福ブログバックアップ"
PASSKEY = Path.home() / "Library/Application Support/Amaguri Daifuku/passkey.json"
SOURCES = (
    "content", "static", "data", "themes", "layouts", "archetypes",
    "i18n", "assets", "admin", "hugo.toml", ".gitignore", ".gitmodules",
    "assign_shortlinks.py",
)
EXCLUDED = {"admin/.passkey-deps", "admin/__pycache__"}
REQUIRED = {"公開用.tar.gz", "復元用.tar.gz", "SHA256SUMS.txt"}
pending = threading.Event()


def archive(target, source, names):
    def include(entry):
        return None if entry.name in EXCLUDED else entry

    with tarfile.open(target, "w:gz") as out:
        for name in names:
            out.add(source / name, arcname=name, filter=include)


def digest(path):
    with path.open("rb") as source:
        checksum = hashlib.sha256()
        for block in iter(lambda: source.read(1024 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest()


def create_snapshot(root=ROOT, destination=DESTINATION, passkey=PASSKEY):
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".作成中-", dir=destination) as temporary:
        workspace = Path(temporary)
        snapshot = workspace / "snapshot"
        snapshot.mkdir(mode=0o700)
        source = workspace / "source"
        source.mkdir()
        for name in SOURCES:
            original = root / name
            if original.is_dir():
                ignore = shutil.ignore_patterns(".passkey-deps", "__pycache__") if name == "admin" else None
                shutil.copytree(original, source / name, symlinks=True, ignore=ignore)
            else:
                shutil.copy2(original, source / name)
        archive(snapshot / "復元用.tar.gz", source, SOURCES)

        public = workspace / "public"
        subprocess.run(
            ["hugo", "--source", str(source), "--noBuildLock", "--buildDrafts=false",
             "--cacheDir", str(workspace / "hugo-cache"), "--destination", str(public)],
            env=dict(os.environ, HUGO_RESOURCEDIR=str(workspace / "resources")),
            check=True, capture_output=True, timeout=180,
        )
        if not (public / "index.html").is_file():
            raise RuntimeError("公開用の index.html が生成されませんでした")
        archive(snapshot / "公開用.tar.gz", public, sorted(p.name for p in public.iterdir()))
        if passkey.is_file():
            archive(snapshot / "管理画面パスキー登録情報.tar.gz", passkey.parent, [passkey.name])

        checksums = []
        for entry in sorted(snapshot.glob("*.tar.gz")):
            with tarfile.open(entry) as saved:
                if not saved.getmembers():
                    raise RuntimeError(f"空のアーカイブです: {entry.name}")
            checksums.append(f"{digest(entry)}  ./{entry.name}\n")
        (snapshot / "SHA256SUMS.txt").write_text("".join(checksums), encoding="utf-8")

        # Publish the completed set with a single rename on the same volume.
        completed = destination / datetime.now().strftime("%Y-%m-%d_%H%M%S_%f")
        snapshot.rename(completed)

    snapshots = sorted(
        item for item in destination.iterdir()
        if not item.is_symlink() and item.is_dir()
        and re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{6}(?:_\d{6})?", item.name)
        and all((item / name).is_file() for name in REQUIRED)
    )
    for old in snapshots[:-3]:
        shutil.rmtree(old)
    return completed


def _run():
    while True:
        pending.wait()
        pending.clear()
        try:
            DESTINATION.mkdir(mode=0o700, parents=True, exist_ok=True)
            with (DESTINATION / ".backup.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                completed = create_snapshot()
            print(f"  ブログバックアップ完了: {completed.name}", flush=True)
        except (OSError, RuntimeError, tarfile.TarError, subprocess.SubprocessError) as error:
            print(f"  ブログバックアップ失敗: {error}", flush=True)


def start():
    threading.Thread(target=_run, name="blog-backup", daemon=True).start()


def request():
    pending.set()
