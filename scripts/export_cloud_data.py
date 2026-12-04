"""Create a consistent, secret-free archive for moving Xiaosu state to a cloud disk."""

import argparse
import json
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

from app.config import Config


def export_data(output: Path) -> dict[str, int]:
    cfg = Config.load()
    source = cfg.data_dir / "xiaosu.sqlite"
    if not source.is_file():
        raise FileNotFoundError(f"SQLite database not found: {source}")

    with tempfile.TemporaryDirectory(prefix="xiaosu-cloud-") as temporary:
        snapshot = Path(temporary) / "xiaosu.sqlite"
        with closing(sqlite3.connect(source)) as source_db, closing(
            sqlite3.connect(snapshot)
        ) as snapshot_db:
            source_db.backup(snapshot_db)
            snapshot_db.execute(
                "DELETE FROM settings WHERE key IN ('public_base_url','llm_api_key')"
            )
            snapshot_db.commit()
            counts = {
                table: snapshot_db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("documents", "chunks", "turns")
            }

        output.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(snapshot, "data/xiaosu.sqlite")
            for log in sorted(cfg.log_dir.glob("*.log*")):
                archive.write(log, f"logs/{log.name}")
            archive.writestr(
                "migration.json",
                json.dumps(
                    {"created_at": datetime.now().astimezone().isoformat(), **counts},
                    ensure_ascii=False,
                    indent=2,
                ),
            )
    return counts


def main():
    parser = argparse.ArgumentParser(description="导出迁移到云盘所需的数据库和运行日志")
    parser.add_argument(
        "output",
        nargs="?",
        type=Path,
        default=Path(tempfile.gettempdir())
        / f"xiaosu-cloud-migration-{datetime.now():%Y%m%d-%H%M%S}.zip",
    )
    args = parser.parse_args()
    counts = export_data(args.output.resolve())
    print(f"迁移包已生成：{args.output.resolve()}")
    print("记录统计：" + json.dumps(counts, ensure_ascii=False))
    print("迁移包不包含 .env、模型密钥、钉钉密钥或管理员口令。")


if __name__ == "__main__":
    main()
