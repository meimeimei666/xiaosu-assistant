import sqlite3
import zipfile
from dataclasses import replace

from app.config import Config
from app.db import Database
from scripts import export_cloud_data, import_cloud_data


def test_cloud_paths_use_persistent_environment_and_public_url(monkeypatch, tmp_path):
    monkeypatch.setattr("app.config.dotenv_values", lambda _: {})
    monkeypatch.setenv("HOST", "0.0.0.0")
    monkeypatch.setenv("ADMIN_PASSWORD", "test-only")
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://xiaosu.example")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "persistent-data"))
    monkeypatch.setenv("LOG_DIR", str(tmp_path / "persistent-logs"))

    cfg = Config.load()

    assert cfg.public == "https://xiaosu.example"
    assert cfg.data_dir == tmp_path / "persistent-data"
    assert cfg.log_dir == tmp_path / "persistent-logs"


def test_export_import_preserves_database_and_logs_without_old_public_url(monkeypatch, tmp_path):
    source = replace(
        Config.load(),
        data_dir=tmp_path / "source-data",
        log_dir=tmp_path / "source-logs",
    )
    database = Database(source.data_dir / "xiaosu.sqlite")
    database.set("public_base_url", "http://192.168.1.4:8010")
    database.set("llm_api_key", "must-not-be-exported")
    database.set("model", "demo-model")
    with database.connect() as db:
        db.execute(
            "INSERT INTO turns(id,user,room,question,answer,model) VALUES (?,?,?,?,?,?)",
            ("turn-1", "employee", "group", "年假有几天？", "10 天", "demo-model"),
        )
    source.log_dir.mkdir(parents=True)
    (source.log_dir / "app.log").write_text("request=turn-1 outcome=answered", encoding="utf-8")
    monkeypatch.setattr(export_cloud_data.Config, "load", lambda: source)

    archive = tmp_path / "migration.zip"
    counts = export_cloud_data.export_data(archive)

    assert counts == {"documents": 0, "chunks": 0, "turns": 1}
    with zipfile.ZipFile(archive) as contents:
        assert set(contents.namelist()) == {
            "data/xiaosu.sqlite",
            "logs/app.log",
            "migration.json",
        }
        with contents.open("data/xiaosu.sqlite") as snapshot:
            restored = tmp_path / "snapshot.sqlite"
            restored.write_bytes(snapshot.read())
    with sqlite3.connect(restored) as db:
        assert db.execute("SELECT answer FROM turns WHERE id='turn-1'").fetchone()[0] == "10 天"
        assert db.execute("SELECT value FROM settings WHERE key='model'").fetchone()[0] == "demo-model"
        assert db.execute("SELECT 1 FROM settings WHERE key='public_base_url'").fetchone() is None
        assert db.execute("SELECT 1 FROM settings WHERE key='llm_api_key'").fetchone() is None

    target = replace(
        source,
        data_dir=tmp_path / "cloud-data",
        log_dir=tmp_path / "cloud-logs",
    )
    monkeypatch.setattr(import_cloud_data.Config, "load", lambda: target)
    assert import_cloud_data.import_data(archive) == counts
    restored_db = Database(target.data_dir / "xiaosu.sqlite")
    assert restored_db.rows("SELECT answer FROM turns WHERE id='turn-1'")[0]["answer"] == "10 天"
    assert (target.log_dir / "app.log").read_text(encoding="utf-8") == "request=turn-1 outcome=answered"


def test_cloud_import_rejects_archive_path_traversal(tmp_path, monkeypatch):
    target = replace(Config.load(), data_dir=tmp_path / "data", log_dir=tmp_path / "logs")
    monkeypatch.setattr(import_cloud_data.Config, "load", lambda: target)
    archive = tmp_path / "invalid.zip"
    with zipfile.ZipFile(archive, "w") as contents:
        contents.writestr("../outside.txt", "not allowed")
        contents.writestr("data/xiaosu.sqlite", "not a database")

    try:
        import_cloud_data.import_data(archive)
    except ValueError as exc:
        assert "路径" in str(exc)
    else:
        raise AssertionError("path traversal archive was accepted")
