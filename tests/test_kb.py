from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Event

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.db import Database
from app.kb import index
from app.kb.index import Library, parse


def test_replace_fail_delete(tmp_path):
    db = Database(tmp_path / "store")
    lib = Library(db)
    old = "# 年假\n年假为 8 天。".encode()
    lib.put("公司.md", old)
    first = lib.search("年假")[0]
    assert lib.put("公司.md", old) == "内容未变化"
    assert lib.search("年假")[0]["id"] == first["id"]
    with pytest.raises(ValueError):
        lib.put("公司.md", b"\xff")
    assert db.rows("SELECT status FROM documents")[0]["status"] == "failed"
    assert lib.search("年假")[0]["id"] == first["id"]
    lib.put("公司.md", "# 年假\n年假为 12 天。".encode())
    assert "12 天" in lib.search("年假")[0]["body"]
    assert not db.rows("SELECT id FROM chunks WHERE id=?", (first["id"],))
    lib.delete(db.rows("SELECT id FROM documents")[0]["id"])
    assert not lib.search("年假")


@pytest.mark.parametrize("later", ["delete", "replace"])
def test_inflight_parse_cannot_restore_old_doc(tmp_path, monkeypatch, later):
    db = Database(tmp_path / "store")
    lib = Library(db)
    lib.put("手册.txt", "原始年假".encode())
    began, release = Event(), Event()
    real_parse = index.parse

    def slow(name, raw):
        if raw == b"slow":
            began.set()
            assert release.wait(5)
        return real_parse(name, raw)

    monkeypatch.setattr(index, "parse", slow)
    with ThreadPoolExecutor() as pool:
        work = pool.submit(lib.put, "手册.txt", b"slow")
        assert began.wait(5)
        if later == "delete":
            lib.delete(db.rows("SELECT id FROM documents")[0]["id"])
        else:
            lib.put("手册.txt", "最新的年假".encode())
        release.set()
        assert work.result() == "已被后续操作取代"
    assert [r["body"] for r in db.rows("SELECT body FROM chunks")] == (
        [] if later == "delete" else ["最新的年假"]
    )


def test_pdf_page_text_and_scanned_rejection():
    writer = PdfWriter()
    page = writer.add_blank_page(width=250, height=200)

    def pdf():
        stream = BytesIO()
        writer.write(stream)
        return stream.getvalue()

    with pytest.raises(ValueError):
        parse("scan.pdf", pdf())
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf 10 60 Td (Annual leave policy) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(content)
    segments = parse("guide.pdf", pdf())
    assert (segments[0].section, segments[0].body) == ("第 1 页", "Annual leave policy")
