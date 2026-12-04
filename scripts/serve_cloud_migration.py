"""Serve one local migration archive to the cloud deploy script over HTTPS."""

import argparse
import hmac
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def handler_for(archive: Path, token: str):
    class MigrationHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            if self.path != "/migration.zip":
                self.send_error(404)
                return
            expected = f"Bearer {token}"
            actual = self.headers.get("Authorization", "")
            if not hmac.compare_digest(actual, expected):
                self.send_error(401)
                return

            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(archive.stat().st_size))
            self.send_header("Content-Disposition", 'attachment; filename="xiaosu-migration.zip"')
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with archive.open("rb") as bundle:
                while chunk := bundle.read(1024 * 1024):
                    self.wfile.write(chunk)

    return MigrationHandler


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("--port", required=True, type=int)
    args = parser.parse_args()
    token = os.environ.get("XIAOSU_MIGRATION_TOKEN", "")
    archive = args.archive.resolve()
    if not token or not archive.is_file():
        raise SystemExit("Migration token or archive is missing")
    print(f"Migration server ready on 127.0.0.1:{args.port}", flush=True)
    HTTPServer(("127.0.0.1", args.port), handler_for(archive, token)).serve_forever()


if __name__ == "__main__":
    main()
