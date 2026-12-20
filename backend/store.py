"""変換結果・版（バージョン）・チャットのやりとりを SQLite に保存する。

- documents：変換した文書 1 件ずつ。どの版を「使う版」にしているかを current_version_id で持つ。
- versions：文書の版。変換したものが第 1 版で、チャットで書き換わるたびに新しい版を足す。
  古い版は消さない。どの版から作ったか（parent）も残す。
- messages：チャットのやりとり。Claude の返事には、その回の料金と、作った版を記録する。

ほぼ 1 人がローカルで使う前提なので、接続は呼び出しごとに開いて閉じる素朴な作りにしている。
"""

import json
import os
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

DATA_DIR = Path(os.environ.get("YOMIOKOSHI_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
DB_PATH = DATA_DIR / "yomiokoshi.sqlite3"
# 元の入力ファイル。大きいもの（数百 MB）もあるので DB には入れず、文書の番号で置く
ORIGINALS_DIR = DATA_DIR / "originals"


def original_path(doc_id: int) -> Path:
    return ORIGINALS_DIR / str(doc_id)


def save_original(doc_id: int, data: bytes) -> None:
    ORIGINALS_DIR.mkdir(parents=True, exist_ok=True)
    original_path(doc_id).write_bytes(data)

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    source_name TEXT NOT NULL,          -- 元のファイル名
    filename TEXT NOT NULL,             -- ダウンロード用の .txt の名前
    pages INTEGER,                      -- ページ数（スライドは枚数）。わからなければ NULL
    page_unit TEXT NOT NULL,            -- 「ページ」か「枚」
    thumbnail BLOB,                     -- 1 ページ目の PNG
    conversion_cost TEXT NOT NULL,      -- 変換の使用量と料金（JSON）
    conversion_seconds REAL,            -- 変換にかかった時間（ゆっくり変換は送ってから保存までの時間）
    current_version_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    number INTEGER NOT NULL,            -- 文書の中での版の番号（1 から）
    parent_id INTEGER REFERENCES versions(id),
    origin TEXT NOT NULL,               -- 'convert'（変換）か 'chat'（チャットで修正）か 'edit'（手で修正）
    instruction TEXT,                   -- チャットで修正したときの指示。手で修正したときは直したページ（「3ページ目」など）
    text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (document_id, number)
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,                -- 画面が作る番号（進み具合の問い合わせにも使う）
    source_name TEXT NOT NULL,
    suffix TEXT NOT NULL,
    status TEXT NOT NULL,               -- preparing / waiting / saving / done / error / canceled
    batch_id TEXT,                      -- Batch API の番号（会社は model で決まる）
    model TEXT,                         -- 頼んだモデル（models.yaml の id。前からある仕事は NULL＝既定のモデル）
    total INTEGER,                      -- Claude に頼んだ数（ページ・区切り）
    done INTEGER NOT NULL DEFAULT 0,    -- 返事が来た数
    error TEXT,
    document_id INTEGER,                -- 終わって保存した文書
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS page_images (
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    number INTEGER NOT NULL,            -- 何ページ目・何枚目か（本文の区切りの行と同じ番号）
    image BLOB NOT NULL,                -- 元のページの縮小画像（JPEG）
    PRIMARY KEY (document_id, number)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    role TEXT NOT NULL,                 -- 'user' か 'assistant'
    content TEXT NOT NULL,
    base_version_id INTEGER REFERENCES versions(id),     -- どの版に対する指示・返事か
    created_version_id INTEGER REFERENCES versions(id),  -- この返事で作った版（書き換えなしなら NULL）
    cost TEXT,                          -- 返事の使用量と料金（JSON）
    created_at TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@contextmanager
def connect():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:  # 抜けるときにコミット（例外ならロールバック）
            yield conn
    finally:
        conn.close()


def init() -> None:
    with connect() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        # あとから足した列。前からある DB には足しておく（以前の文書は NULL＝記録なし）
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(documents)")}
        if "conversion_seconds" not in columns:
            conn.execute("ALTER TABLE documents ADD COLUMN conversion_seconds REAL")
        if "model" not in {r["name"] for r in conn.execute("PRAGMA table_info(jobs)")}:
            conn.execute("ALTER TABLE jobs ADD COLUMN model TEXT")


def create_document(
    source_name: str,
    filename: str,
    pages: int | None,
    page_unit: str,
    thumbnail: bytes | None,
    conversion_cost: dict,
    text: str,
    page_images: dict[int, bytes] | None = None,
    conversion_seconds: float | None = None,
) -> int:
    """変換結果を第 1 版として保存し、文書の id を返す。page_images は {ページ番号: JPEG}。"""
    created = now()
    with connect() as conn:
        doc_id = conn.execute(
            "INSERT INTO documents"
            " (source_name, filename, pages, page_unit, thumbnail, conversion_cost, conversion_seconds, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (source_name, filename, pages, page_unit, thumbnail, json.dumps(conversion_cost), conversion_seconds, created),
        ).lastrowid
        version_id = conn.execute(
            "INSERT INTO versions (document_id, number, origin, text, created_at) VALUES (?, 1, 'convert', ?, ?)",
            (doc_id, text, created),
        ).lastrowid
        conn.execute("UPDATE documents SET current_version_id = ? WHERE id = ?", (version_id, doc_id))
        conn.executemany(
            "INSERT INTO page_images (document_id, number, image) VALUES (?, ?, ?)",
            [(doc_id, n, img) for n, img in (page_images or {}).items()],
        )
    return doc_id


def list_documents() -> list[dict]:
    """新しい順の一覧。本文は含めない。"""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT d.id, d.source_name, d.filename, d.pages, d.page_unit, d.created_at, d.conversion_cost,
                   d.conversion_seconds,
                   d.thumbnail IS NOT NULL AS has_thumbnail,
                   (SELECT COUNT(*) FROM versions v WHERE v.document_id = d.id) AS version_count,
                   (SELECT number FROM versions v WHERE v.id = d.current_version_id) AS current_version,
                   (SELECT MAX(created_at) FROM versions v WHERE v.document_id = d.id) AS updated_at
            FROM documents d ORDER BY d.id DESC
            """
        ).fetchall()
        chat_costs = chat_cost_totals(conn)
    return [summary(dict(r), chat_costs.get(r["id"], NO_COST)) for r in rows]


# 料金の合計：(usd, jpy, そのうち請求のない分の usd, jpy)
Totals = tuple[float, float, float, float]
NO_COST: Totals = (0.0, 0.0, 0.0, 0.0)


def cost_totals(c: dict) -> Totals:
    sub = False
    return (c["usd"], c["jpy"], c["usd"] if sub else 0.0, c["jpy"] if sub else 0.0)


def add_totals(a: Totals, b: Totals) -> Totals:
    return tuple(x + y for x, y in zip(a, b))  # type: ignore[return-value]


def chat_cost_totals(conn, document_id: int | None = None) -> dict[int, Totals]:
    sql = "SELECT document_id, cost FROM messages WHERE cost IS NOT NULL"
    params: tuple = ()
    if document_id is not None:
        sql += " AND document_id = ?"
        params = (document_id,)
    totals: dict[int, Totals] = {}
    for r in conn.execute(sql, params):
        totals[r["document_id"]] = add_totals(totals.get(r["document_id"], NO_COST), cost_totals(json.loads(r["cost"])))
    return totals


def summary(row: dict, chat_cost: Totals) -> dict:
    conversion = json.loads(row.pop("conversion_cost"))
    row["has_thumbnail"] = bool(row["has_thumbnail"])
    row["has_original"] = original_path(row["id"]).is_file()
    usd, jpy, sub_usd, sub_jpy = add_totals(cost_totals(conversion), chat_cost)
    row["total_usd"] = round(usd, 6)
    row["total_jpy"] = round(jpy, 2)
    return row


def get_document(doc_id: int) -> dict | None:
    """一覧の項目に、変換の料金・版の一覧・使う版の本文・やりとりを加えたもの。"""
    with connect() as conn:
        row = conn.execute(
            """
            SELECT d.id, d.source_name, d.filename, d.pages, d.page_unit, d.created_at, d.conversion_cost,
                   d.conversion_seconds,
                   d.current_version_id, d.thumbnail IS NOT NULL AS has_thumbnail
            FROM documents d WHERE d.id = ?
            """,
            (doc_id,),
        ).fetchone()
        if row is None:
            return None
        doc = dict(row)
        conversion_cost = json.loads(doc["conversion_cost"])
        # 文字数は、見積もり（estimate.count_chars）と同じく空白と改行を除いて数える
        versions = [
            {**{k: v[k] for k in v.keys() if k != "text"}, "chars": sum(1 for c in v["text"] if not c.isspace())}
            for v in conn.execute(
                """
                SELECT v.id, v.number, v.origin, v.instruction, v.created_at, p.number AS parent_number,
                       v.text
                FROM versions v LEFT JOIN versions p ON p.id = v.parent_id
                WHERE v.document_id = ? ORDER BY v.number
                """,
                (doc_id,),
            )
        ]
        current = conn.execute("SELECT number, text FROM versions WHERE id = ?", (doc["current_version_id"],)).fetchone()
        messages = []
        for m in conn.execute(
            """
            SELECT m.id, m.role, m.content, m.cost, m.created_at,
                   b.number AS base_version, c.number AS created_version
            FROM messages m
            LEFT JOIN versions b ON b.id = m.base_version_id
            LEFT JOIN versions c ON c.id = m.created_version_id
            WHERE m.document_id = ? ORDER BY m.id
            """,
            (doc_id,),
        ):
            m = dict(m)
            m["cost"] = json.loads(m["cost"]) if m["cost"] else None
            messages.append(m)
        chat_cost = chat_cost_totals(conn, doc_id).get(doc_id, NO_COST)
        page_numbers = [
            r["number"]
            for r in conn.execute("SELECT number FROM page_images WHERE document_id = ? ORDER BY number", (doc_id,))
        ]

    doc = summary(doc, chat_cost)
    doc.update(
        conversion_cost=conversion_cost,
        chat_usd=round(chat_cost[0], 6),
        chat_jpy=round(chat_cost[1], 2),
        version_count=len(versions),
        current_version=current["number"],
        updated_at=max(v["created_at"] for v in versions),
        text=current["text"],
        versions=versions,
        messages=messages,
        page_images=page_numbers,
    )
    return doc


def get_thumbnail(doc_id: int) -> bytes | None:
    with connect() as conn:
        row = conn.execute("SELECT thumbnail FROM documents WHERE id = ?", (doc_id,)).fetchone()
    return row["thumbnail"] if row else None


def get_page_image(doc_id: int, number: int) -> bytes | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT image FROM page_images WHERE document_id = ? AND number = ?", (doc_id, number)
        ).fetchone()
    return row["image"] if row else None


def get_version(doc_id: int, version_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT id, number, text FROM versions WHERE id = ? AND document_id = ?", (version_id, doc_id)
        ).fetchone()
    return dict(row) if row else None


def set_current_version(doc_id: int, version_id: int) -> bool:
    with connect() as conn:
        ok = conn.execute(
            "SELECT 1 FROM versions WHERE id = ? AND document_id = ?", (version_id, doc_id)
        ).fetchone()
        if ok:
            conn.execute("UPDATE documents SET current_version_id = ? WHERE id = ?", (version_id, doc_id))
    return bool(ok)


def lineage(conn, version_id: int) -> set[int]:
    """その版と、もとになった版をさかのぼった id の集まり。"""
    ids: set[int] = set()
    current: int | None = version_id
    while current is not None and current not in ids:
        ids.add(current)
        row = conn.execute("SELECT parent_id FROM versions WHERE id = ?", (current,)).fetchone()
        current = row["parent_id"] if row else None
    return ids


def recent_messages(doc_id: int, base_version_id: int, limit: int) -> list[dict]:
    """チャットの文脈に使う直近のやりとり（古い順）。

    直す版に至る流れのやりとりだけを使う。別の版で行った修正を Claude が見ると、
    選んだ版にもその修正をやり直してしまうことがあるため。
    """
    with connect() as conn:
        allowed = lineage(conn, base_version_id)
        rows = conn.execute(
            "SELECT role, content, base_version_id, created_version_id FROM messages"
            " WHERE document_id = ? ORDER BY id",
            (doc_id,),
        ).fetchall()
    kept = []
    # user と assistant の組ごとに判断する（assistant が作った版も流れの中にあること）
    for user, assistant in zip(rows[0::2], rows[1::2]):
        if user["base_version_id"] not in allowed:
            continue
        if assistant["created_version_id"] is not None and assistant["created_version_id"] not in allowed:
            continue
        kept += [{"role": "user", "content": user["content"]}, {"role": "assistant", "content": assistant["content"]}]
    return kept[-limit:]


def record_chat(
    doc_id: int,
    base_version_id: int,
    instruction: str,
    reply: str,
    cost: dict,
    new_text: str | None,
) -> int | None:
    """やりとりを保存する。new_text があれば新しい版を作って「使う版」にし、その id を返す。"""
    created = now()
    with connect() as conn:
        new_version_id = None
        if new_text is not None:
            number = conn.execute(
                "SELECT COALESCE(MAX(number), 0) + 1 FROM versions WHERE document_id = ?", (doc_id,)
            ).fetchone()[0]
            new_version_id = conn.execute(
                "INSERT INTO versions (document_id, number, parent_id, origin, instruction, text, created_at)"
                " VALUES (?, ?, ?, 'chat', ?, ?, ?)",
                (doc_id, number, base_version_id, instruction, new_text, created),
            ).lastrowid
            conn.execute("UPDATE documents SET current_version_id = ? WHERE id = ?", (new_version_id, doc_id))
        conn.execute(
            "INSERT INTO messages (document_id, role, content, base_version_id, created_at) VALUES (?, 'user', ?, ?, ?)",
            (doc_id, instruction, base_version_id, created),
        )
        conn.execute(
            "INSERT INTO messages (document_id, role, content, base_version_id, created_version_id, cost, created_at)"
            " VALUES (?, 'assistant', ?, ?, ?, ?, ?)",
            (doc_id, reply, base_version_id, new_version_id, json.dumps(cost), created),
        )
    return new_version_id


def record_edit(doc_id: int, base_version_id: int, where: str, new_text: str) -> int:
    """手で直した本文を新しい版にして「使う版」にし、その id を返す。LLM は呼ばないので料金はない。"""
    with connect() as conn:
        number = conn.execute(
            "SELECT COALESCE(MAX(number), 0) + 1 FROM versions WHERE document_id = ?", (doc_id,)
        ).fetchone()[0]
        version_id = conn.execute(
            "INSERT INTO versions (document_id, number, parent_id, origin, instruction, text, created_at)"
            " VALUES (?, ?, ?, 'edit', ?, ?, ?)",
            (doc_id, number, base_version_id, where, new_text, now()),
        ).lastrowid
        conn.execute("UPDATE documents SET current_version_id = ? WHERE id = ?", (version_id, doc_id))
    return version_id


def delete_document(doc_id: int) -> bool:
    """文書を、すべての版・やりとりと一緒に消す（元に戻せない）。"""
    with connect() as conn:
        # versions・messages は外部キーの ON DELETE CASCADE で一緒に消える
        deleted = conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,)).rowcount
    # 番号は使い回されるので、元のファイルも必ず消す（別の文書のものとして出さないように）
    original_path(doc_id).unlink(missing_ok=True)
    return deleted > 0


# ---------------------------------------------------------------- ゆっくり変換（Batch API）の仕事

JOBS_DIR = DATA_DIR / "jobs"
JOB_FIELDS = "id, source_name, suffix, model, status, batch_id, total, done, error, document_id, created_at, updated_at"


def job_dir(job_id: str) -> Path:
    return JOBS_DIR / job_id


def create_job(job_id: str, source_name: str, suffix: str, model: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO jobs (id, source_name, suffix, model, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'preparing', ?, ?)",
            (job_id, source_name, suffix, model, now(), now()),
        )


def update_job(job_id: str, **fields) -> None:
    fields["updated_at"] = now()
    columns = ", ".join(f"{k} = ?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE jobs SET {columns} WHERE id = ?", (*fields.values(), job_id))


def get_job(job_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute(f"SELECT {JOB_FIELDS} FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return dict(row) if row else None


def list_jobs(statuses: tuple[str, ...]) -> list[dict]:
    marks = ", ".join("?" for _ in statuses)
    with connect() as conn:
        rows = conn.execute(
            f"SELECT {JOB_FIELDS} FROM jobs WHERE status IN ({marks}) ORDER BY created_at", statuses
        ).fetchall()
    return [dict(r) for r in rows]


def delete_job(job_id: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    shutil.rmtree(job_dir(job_id), ignore_errors=True)
