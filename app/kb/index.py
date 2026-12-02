import re
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from math import log
from pathlib import Path
from uuid import uuid4

import jieba
from pypdf import PdfReader

from app.db import Database

STOP = set(
    "公司 员工 我 我们 的 有 是 吗 每年 怎么 什么 哪些 多少 几天 请问 可以 需要 一共 一下 一 在 了 和 天 年 个 谁 要".split()
)
for term in ("年假", "工龄", "报销", "调休", "入职"):
    jieba.add_word(term, freq=100000)


def words(text: str) -> list[str]:
    return [w for w in jieba.lcut(text.lower()) if w not in STOP and re.fullmatch(r"[\w]+", w)]


@dataclass(frozen=True)
class Segment:
    section: str
    body: str


def parse(name: str, raw: bytes) -> list[Segment]:
    suffix = Path(name).suffix.lower()
    pages: list[tuple[str, str]]
    if suffix == ".pdf":
        reader = PdfReader(BytesIO(raw))
        pages = [(f"第 {i} 页", p.extract_text() or "") for i, p in enumerate(reader.pages, 1)]
    else:
        pages = [("正文", raw.decode("utf-8-sig"))]
    chunks = []
    for section, page in pages:
        # Preserve contiguous original text, including punctuation and line breaks.
        for block in re.split(r"\n\s*\n", page.replace("\r\n", "\n")):
            lines = []
            for line in block.splitlines():
                if suffix == ".md" and re.match(r"^#{1,6}\s+", line):
                    if lines:
                        chunks.append(Segment(section, "\n".join(lines).strip()))
                        lines.clear()
                    section = re.sub(r"^#{1,6}\s+", "", line).strip()
                else:
                    lines.append(line)
            body = "\n".join(lines).strip()
            if body:
                chunks.append(Segment(section, body))
    result = [
        Segment(c.section, c.body[i : i + 650]) for c in chunks for i in range(0, len(c.body), 650)
    ]
    if not result:
        raise ValueError("未找到可索引文字，请上传文本版文件")
    return result


class Library:
    def __init__(self, db: Database):
        self.db = db
        if db.setting("tokenizer", "") != "hr-v1":
            with db.connect() as conn:
                for row in conn.execute("SELECT id,section,body FROM chunks").fetchall():
                    conn.execute(
                        "UPDATE chunks SET tokens=? WHERE id=?",
                        (" ".join(words(row["section"] + " " + row["body"])), row["id"]),
                    )
                conn.execute("INSERT OR REPLACE INTO settings VALUES ('tokenizer','hr-v1')")

    def put(self, name: str, raw: bytes) -> str:
        name = Path(name.replace("\\", "/")).name.strip()
        if Path(name).suffix.lower() not in {".md", ".txt", ".pdf"}:
            raise ValueError("请选择 Markdown、TXT 或文本 PDF 文件")
        if len(raw) > 8 * 1024 * 1024:
            raise ValueError("单个文档上限为 8 MB")
        digest, ticket = sha256(raw).hexdigest(), uuid4().hex
        with self.db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute("SELECT * FROM documents WHERE name=?", (name,)).fetchone()
            if old and old["active_hash"] == digest:
                conn.execute(
                    "UPDATE documents SET status='indexed',ticket=?,error='' WHERE id=?",
                    (ticket, old["id"]),
                )
                return "内容未变化"
            conn.execute(
                """INSERT INTO documents(name,ticket,status) VALUES (?,?,'pending')
                ON CONFLICT(name) DO UPDATE SET ticket=excluded.ticket,status='pending',error=''""",
                (name, ticket),
            )
        try:
            segments = parse(name, raw)
            rows = [
                (
                    uuid4().hex,
                    i,
                    part.section,
                    part.body,
                    " ".join(words(part.section + " " + part.body)),
                )
                for i, part in enumerate(segments, 1)
            ]
        except Exception as exc:
            reason = (
                str(exc)
                if isinstance(exc, ValueError) and not isinstance(exc, UnicodeError)
                else "解析失败，请检查文件格式或 UTF-8 编码"
            )
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE documents SET status='failed',error=? WHERE ticket=?", (reason[:160], ticket)
                )
            raise ValueError(reason[:160]) from exc
        with self.db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT id FROM documents WHERE ticket=?", (ticket,)).fetchone()
            if not row:
                return "已被后续操作取代"
            doc = row["id"]
            conn.execute("DELETE FROM chunks WHERE document=?", (doc,))
            conn.executemany(
                "INSERT INTO chunks(id,ordinal,section,body,tokens,document) VALUES (?,?,?,?,?,?)",
                [(*chunk, doc) for chunk in rows],
            )
            conn.execute(
                """UPDATE documents SET active_hash=?,revision=?,status='indexed',error='',
                updated=CURRENT_TIMESTAMP WHERE id=?""",
                (digest, ticket, doc),
            )
        return "索引已更新"

    def delete(self, doc: int):
        with self.db.connect() as conn:
            conn.execute("DELETE FROM documents WHERE id=?", (doc,))

    def search(self, query: str) -> list[dict]:
        docs = self.db.rows("""SELECT c.id,c.ordinal,c.section,c.body,c.tokens,d.name
            FROM chunks c JOIN documents d ON d.id=c.document""")
        terms = set(words(query))
        if not docs or not terms:
            return []
        bags = [Counter(doc.pop("tokens").split()) for doc in docs]
        avg_len = sum(b.total() for b in bags) / len(bags) or 1
        weights = {
            t: log(1 + (len(bags) - df + 0.5) / (df + 0.5))
            for t in terms
            if (df := sum(t in bag for bag in bags))
        }
        hits = []
        for doc, bag in zip(docs, bags):
            length = 1.2 * (0.25 + 0.75 * bag.total() / avg_len)
            score = sum(w * bag[t] * 2.2 / (bag[t] + length) for t, w in weights.items())
            exact_topic = any(len(t) >= 2 and t in bag for t in terms)
            if exact_topic and (score >= 1.1 or (len(bags) <= 3 and score > 0)):
                hits.append((score, doc))
        hits.sort(key=lambda hit: hit[0], reverse=True)
        return [doc for score, doc in hits[:3] if score >= hits[0][0] * 0.55]
