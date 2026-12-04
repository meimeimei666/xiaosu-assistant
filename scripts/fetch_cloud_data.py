"""Download one migration archive over HTTPS using a one-time bearer token."""

import argparse
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

MAX_ARCHIVE_BYTES = 100 * 1024 * 1024


def fetch(url: str, token: str, output: Path):
    if urlsplit(url).scheme != "https":
        raise ValueError("迁移包地址必须使用 HTTPS")
    request = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "User-Agent": "xiaosu-cloud-migration"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        if response.status != 200:
            raise RuntimeError("云端数据迁移包下载失败")
        with output.open("wb") as archive:
            remaining = MAX_ARCHIVE_BYTES + 1
            while remaining:
                chunk = response.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                archive.write(chunk)
                remaining -= len(chunk)
    if output.stat().st_size > MAX_ARCHIVE_BYTES:
        output.unlink(missing_ok=True)
        raise ValueError("迁移包超过 100 MiB")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("token")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    fetch(args.url, args.token, args.output)
    print("迁移包下载完成。")


if __name__ == "__main__":
    main()
