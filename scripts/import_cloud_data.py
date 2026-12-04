"""Restore an export_cloud_data.py archive before the web service starts."""

import argparse
import json
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path, PurePosixPath

from app.config import Config


MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
DATABASE_MEMBER = "data/xiaosu.sqlite"


def import_data(archive_path: Path) -> dict[str, int]:
    cfg = Config.load()
    if archive_path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ValueError("迁移包超过 100 MiB")

    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path) as archive:
        members = archive.infolist()
        for member in members:
            path = PurePosixPath(member.filename)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("迁移包包含无效路径")
            if member.file_size > MAX_ARCHIVE_BYTES:
                raise ValueError("迁移包内单个文件超过 100 MiB")

        if DATABASE_MEMBER not in archive.namelist():
            raise ValueError("迁移包缺少 SQLite 数据库")

        with tempfile.TemporaryDirectory(dir=cfg.data_dir, prefix="restore-") as temporary:
            staging = Path(temporary)
            archive.extract(DATABASE_MEMBER, staging)
            imported_db = staging / DATABASE_MEMBER
            with closing(sqlite3.connect(imported_db)) as db:
                check = db.execute("PRAGMA integrity_check").fetchone()[0]
                if check != "ok":
                    raise ValueError("迁移数据库校验失败")
                db.execute(
                    "DELETE FROM settings WHERE key IN ('public_base_url','llm_api_key')"
                )
                counts = {
                    table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    for table in ("documents", "chunks", "turns")
                }
            destination = cfg.data_dir / "xiaosu.sqlite"
            imported_db.replace(destination)
            for suffix in ("-wal", "-shm"):
                Path(str(destination) + suffix).unlink(missing_ok=True)
            for member in members:
                if member.filename.startswith("logs/") and not member.is_dir():
                    name = PurePosixPath(member.filename).name
                    with archive.open(member) as source, (cfg.log_dir / name).open("wb") as target:
                        shutil.copyfileobj(source, target)
    return counts


def main():
    parser = argparse.ArgumentParser(description="恢复迁移包中的数据库与运行日志")
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    counts = import_data(args.archive.resolve())
    print("云端数据已恢复：" + json.dumps(counts, ensure_ascii=False))


if __name__ == "__main__":
    main()
