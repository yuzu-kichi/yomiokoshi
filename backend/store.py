"""変換結果・版（バージョン）・チャットのやりとりを SQLite に保存する。

- documents：変換した文書 1 件ずつ。どの版を「使う版」にしているかを current_version_id で持つ。
- versions：文書の版。変換したものが第 1 版で、チャットで書き換わるたびに新しい版を足す。
  古い版は消さない。どの版から作ったか（parent）も残す。
  版は言語（lang）を持つ。原文は空文字、翻訳は en・zh-Hans・ja-easy など。番号は言語ごとに 1 から数え、
  翻訳の版の親は、元にした原文の版。翻訳を直しても原文の版の流れは変わらない。
- translations：翻訳の言語ごとの「使う版」（原文の使う版は documents.current_version_id）。
- messages：チャットのやりとり。Claude の返事には、その回の料金と、作った版を記録する。
- languages：利用者が名前で指定した翻訳の言語（タイ語など）の区切りの行の形。文書をまたいで使う。
- language_names：入力された言語の名前を LLM で確かめた結果（同じ名前は二度確かめない）。
- extra_costs：版にならない LLM の呼び出し（言語の名前の確認）の料金。

ほぼ 1 人がローカルで使う前提なので、接続は呼び出しごとに開いて閉じる素朴な作りにしている。
"""

import json
import os
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA_DIR = Path(os.environ.get("YOMIOKOSHI_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
DB_PATH = DATA_DIR / "yomiokoshi.sqlite3"
# 元の入力ファイル。大きいもの（数百 MB）もあるので DB には入れず、文書の番号で置く
ORIGINALS_DIR = DATA_DIR / "originals"
JST = timezone(timedelta(hours=9), "JST")


# 音声ファイル（MP3）。版ごとに 1 つ。audio/<文書の番号>/<版の番号>.mp3 と、長さなどを書いた .json
AUDIO_DIR = DATA_DIR / "audio"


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
    source_lang TEXT,                   -- 原文の言語（ja・en など）。NULL は判定していない
    lang_cost TEXT,                     -- 原文の言語の判定の使用量と料金（JSON）。NULL は判定していない
    current_version_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    lang TEXT NOT NULL DEFAULT '',      -- 言語。原文は ''、翻訳は 'en' など
    number INTEGER NOT NULL,            -- 文書と言語の中での版の番号（1 から）
    parent_id INTEGER REFERENCES versions(id),
    origin TEXT NOT NULL,               -- 'convert'（変換）・'chat'（チャットで修正）・'edit'（手で修正）・'translate'（翻訳）・'rest'（残りのページの変換）
    instruction TEXT,                   -- チャットで修正したときの指示。手で修正したときは直したページ（「3ページ目」など）
    text TEXT NOT NULL,
    cost TEXT,                          -- 翻訳の使用量と料金（JSON）。ほかは NULL（チャットの料金は messages に持つ）
    created_at TEXT NOT NULL,
    UNIQUE (document_id, lang, number)
);
CREATE TABLE IF NOT EXISTS translations (
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    lang TEXT NOT NULL,
    current_version_id INTEGER NOT NULL REFERENCES versions(id),
    PRIMARY KEY (document_id, lang)
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,                -- 画面が作る番号（進み具合の問い合わせにも使う）
    source_name TEXT NOT NULL,
    suffix TEXT NOT NULL,
    status TEXT NOT NULL,               -- preparing / running / waiting / saving / canceling / done / error / canceled
    batch_id TEXT,                      -- Batch API の番号（会社は model で決まる）
    model TEXT,                         -- 頼んだモデル（models.yaml の id。前からある仕事は NULL＝既定のモデル）
    total INTEGER,                      -- Claude に頼んだ数（ページ・区切り）
    done INTEGER NOT NULL DEFAULT 0,    -- 返事が来た数
    error TEXT,
    document_id INTEGER,                -- 終わって保存した文書
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'batch', -- now（通常の変換）/ batch（ゆっくり変換）
    options TEXT                        -- 呼び方の追加の指定（JSON）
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
CREATE TABLE IF NOT EXISTS languages (
    code TEXT PRIMARY KEY,              -- BCP 47 の言語タグ（th・eo・tlh など）。版の lang にも使う
    label TEXT NOT NULL,                -- 画面に出す名前（タイ語）
    page TEXT NOT NULL,                 -- 区切りの行の形（{n} 番号、{total} 全体の数）
    slide TEXT NOT NULL,
    figure TEXT NOT NULL,               -- 図の説明の言葉（[ภาพ: 〜] の ภาพ）
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS language_names (
    name TEXT PRIMARY KEY,              -- 入力された名前（NFKC・小文字・前後の空白を除いたもの）
    result TEXT NOT NULL,               -- 確かめた結果（JSON：status・code・candidates）
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS extra_costs (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,                 -- 'language_name'（言語の名前の確認）
    note TEXT NOT NULL,                 -- 画面に出す説明（入力された名前など）
    cost TEXT NOT NULL,                 -- 使用量と料金（JSON）
    created_at TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def next_number(conn, doc_id: int, lang: str) -> int:
    """その言語の次の版の番号。"""
    return conn.execute(
        "SELECT COALESCE(MAX(number), 0) + 1 FROM versions WHERE document_id = ? AND lang = ?", (doc_id, lang)
    ).fetchone()[0]


def version_lang(conn, version_id: int) -> str:
    return conn.execute("SELECT lang FROM versions WHERE id = ?", (version_id,)).fetchone()["lang"]


def make_current(conn, doc_id: int, version_id: int, lang: str) -> None:
    """その言語の「使う版」にする。原文は documents に、翻訳は translations に持つ。"""
    if lang:
        conn.execute(
            "INSERT INTO translations (document_id, lang, current_version_id) VALUES (?, ?, ?)"
            " ON CONFLICT (document_id, lang) DO UPDATE SET current_version_id = excluded.current_version_id",
            (doc_id, lang, version_id),
        )
    else:
        conn.execute("UPDATE documents SET current_version_id = ? WHERE id = ?", (version_id, doc_id))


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


def migrate_versions_for_languages() -> None:
    """前からある DB の versions に、言語（lang）と翻訳の料金（cost）を足す。

    番号の重なりの決まり（UNIQUE）を「文書ごと」から「文書と言語ごと」に変えるので、表を作り直す
    （SQLite は決まりをあとから変えられない）。前の版はすべて原文（lang = ''）として移す。
    移す前に DB を写しておく（yomiokoshi.sqlite3.bak-日時）。
    """
    if not DB_PATH.exists():
        return
    with connect() as conn:
        tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "versions" not in tables:
            return
        if "lang" in {r["name"] for r in conn.execute("PRAGMA table_info(versions)")}:
            return
        # 名前の時刻は日本時間（コンテナの時計は世界標準時のため）
        stamp = datetime.now(JST).strftime("%Y%m%d-%H%M%S")
        backup = DB_PATH.with_name(f"{DB_PATH.name}.bak-{stamp}")
        with sqlite3.connect(backup) as dst:
            conn.backup(dst)
    # 表の作り直しは、外部キーの確かめを止めて 1 つのトランザクションで行う（SQLite の手順どおり）
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        with conn:
            conn.execute(
                """
                CREATE TABLE versions_new (
                    id INTEGER PRIMARY KEY,
                    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    lang TEXT NOT NULL DEFAULT '',
                    number INTEGER NOT NULL,
                    parent_id INTEGER REFERENCES versions(id),
                    origin TEXT NOT NULL,
                    instruction TEXT,
                    text TEXT NOT NULL,
                    cost TEXT,
                    created_at TEXT NOT NULL,
                    UNIQUE (document_id, lang, number)
                )
                """
            )
            conn.execute(
                "INSERT INTO versions_new (id, document_id, lang, number, parent_id, origin, instruction, text, created_at)"
                " SELECT id, document_id, '', number, parent_id, origin, instruction, text, created_at FROM versions"
            )
            conn.execute("DROP TABLE versions")
            conn.execute("ALTER TABLE versions_new RENAME TO versions")
            broken = conn.execute("PRAGMA foreign_key_check").fetchall()
            if broken:
                raise RuntimeError(f"版の表の移し替えで、つながりの壊れた行が見つかりました：{broken[:5]}")
    finally:
        conn.close()


def init() -> None:
    migrate_versions_for_languages()
    with connect() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        # あとから足した列。前からある DB には足しておく（以前の文書は NULL＝記録なし）
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(documents)")}
        if "conversion_seconds" not in columns:
            conn.execute("ALTER TABLE documents ADD COLUMN conversion_seconds REAL")
        for column in ("source_lang", "lang_cost"):
            if column not in columns:
                conn.execute(f"ALTER TABLE documents ADD COLUMN {column} TEXT")
        job_columns = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)")}
        if "model" not in job_columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN model TEXT")
        if "mode" not in job_columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN mode TEXT NOT NULL DEFAULT 'batch'")
        if "options" not in job_columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN options TEXT")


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
    source_lang: str | None = None,
    lang_cost: dict | None = None,
) -> int:
    """変換結果を第 1 版として保存し、文書の id を返す。page_images は {ページ番号: JPEG}。
    source_lang・lang_cost は原文の言語の判定の結果と料金（判定しなかったときは None）。"""
    created = now()
    with connect() as conn:
        doc_id = conn.execute(
            "INSERT INTO documents"
            " (source_name, filename, pages, page_unit, thumbnail, conversion_cost, conversion_seconds,"
            "  source_lang, lang_cost, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                source_name,
                filename,
                pages,
                page_unit,
                thumbnail,
                json.dumps(conversion_cost),
                conversion_seconds,
                source_lang,
                json.dumps(lang_cost) if lang_cost else None,
                created,
            ),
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
                   d.conversion_seconds, d.lang_cost,
                   d.thumbnail IS NOT NULL AS has_thumbnail,
                   (SELECT COUNT(*) FROM versions v WHERE v.document_id = d.id AND v.lang = '') AS version_count,
                   (SELECT number FROM versions v WHERE v.id = d.current_version_id) AS current_version,
                   (SELECT MAX(created_at) FROM versions v WHERE v.document_id = d.id) AS updated_at,
                   (SELECT GROUP_CONCAT(lang) FROM (SELECT DISTINCT lang FROM versions v
                        WHERE v.document_id = d.id AND v.lang != '' ORDER BY lang)) AS translation_langs
            FROM documents d ORDER BY d.id DESC
            """
        ).fetchall()
        chat_costs = chat_cost_totals(conn)
        translation_costs = translation_cost_totals(conn)
        extra_costs = extra_cost_totals(conn)
    return [
        summary(
            dict(r),
            add_totals(
                add_totals(chat_costs.get(r["id"], NO_COST), translation_costs.get(r["id"], NO_COST)),
                extra_costs.get(r["id"], NO_COST),
            ),
        )
        for r in rows
    ]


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


def translation_cost_totals(conn, document_id: int | None = None) -> dict[int, Totals]:
    sql = "SELECT document_id, cost FROM versions WHERE cost IS NOT NULL"
    params: tuple = ()
    if document_id is not None:
        sql += " AND document_id = ?"
        params = (document_id,)
    totals: dict[int, Totals] = {}
    for r in conn.execute(sql, params):
        totals[r["document_id"]] = add_totals(totals.get(r["document_id"], NO_COST), cost_totals(json.loads(r["cost"])))
    return totals


def extra_cost_totals(conn, document_id: int | None = None) -> dict[int, Totals]:
    sql = "SELECT document_id, cost FROM extra_costs"
    params: tuple = ()
    if document_id is not None:
        sql += " WHERE document_id = ?"
        params = (document_id,)
    totals: dict[int, Totals] = {}
    for r in conn.execute(sql, params):
        totals[r["document_id"]] = add_totals(totals.get(r["document_id"], NO_COST), cost_totals(json.loads(r["cost"])))
    return totals


def summary(row: dict, chat_cost: Totals) -> dict:
    """一覧の項目の形にする。chat_cost には、チャット・翻訳・言語の名前の確認の料金の合計を渡す。"""
    conversion = json.loads(row.pop("conversion_cost"))
    lang_cost = row.pop("lang_cost", None)
    row["has_thumbnail"] = bool(row["has_thumbnail"])
    row["has_original"] = original_path(row["id"]).is_file()
    if "translation_langs" in row:  # 一覧だけ：翻訳のある言語と、音声ファイルがあるか
        langs = row.pop("translation_langs")
        row["translation_langs"] = langs.split(",") if langs else []
        row["has_audio"] = any((AUDIO_DIR / str(row["id"])).glob("*.mp3"))
    usd, jpy, sub_usd, sub_jpy = add_totals(cost_totals(conversion), chat_cost)
    if lang_cost:  # 原文の言語の判定
        usd, jpy, sub_usd, sub_jpy = add_totals((usd, jpy, sub_usd, sub_jpy), cost_totals(json.loads(lang_cost)))
    row["total_usd"] = round(usd, 6)
    row["total_jpy"] = round(jpy, 2)
    return row


def get_document(doc_id: int) -> dict | None:
    """一覧の項目に、変換の料金・版の一覧・使う版の本文・やりとりを加えたもの。"""
    with connect() as conn:
        row = conn.execute(
            """
            SELECT d.id, d.source_name, d.filename, d.pages, d.page_unit, d.created_at, d.conversion_cost,
                   d.conversion_seconds, d.source_lang, d.lang_cost,
                   d.current_version_id, d.thumbnail IS NOT NULL AS has_thumbnail
            FROM documents d WHERE d.id = ?
            """,
            (doc_id,),
        ).fetchone()
        if row is None:
            return None
        doc = dict(row)
        conversion_cost = json.loads(doc["conversion_cost"])
        lang_cost = json.loads(doc["lang_cost"]) if doc["lang_cost"] else None
        # 文字数は、見積もり（estimate.count_chars）と同じく空白と改行を除いて数える
        versions = [
            {**{k: v[k] for k in v.keys() if k != "text"}, "chars": sum(1 for c in v["text"] if not c.isspace())}
            for v in conn.execute(
                """
                SELECT v.id, v.lang, v.number, v.origin, v.instruction, v.created_at, p.number AS parent_number,
                       p.lang AS parent_lang, v.cost, v.text
                FROM versions v LEFT JOIN versions p ON p.id = v.parent_id
                WHERE v.document_id = ? ORDER BY v.lang, v.number
                """,
                (doc_id,),
            )
        ]
        for v in versions:
            v["cost"] = json.loads(v["cost"]) if v["cost"] else None
        current = conn.execute("SELECT number, text FROM versions WHERE id = ?", (doc["current_version_id"],)).fetchone()
        # 翻訳：言語ごとの使う版と本文
        translations = [
            dict(r)
            for r in conn.execute(
                """
                SELECT t.lang, t.current_version_id, v.number AS current_version, v.text
                FROM translations t JOIN versions v ON v.id = t.current_version_id
                WHERE t.document_id = ? ORDER BY t.lang
                """,
                (doc_id,),
            )
        ]
        messages = []
        for m in conn.execute(
            """
            SELECT m.id, m.role, m.content, m.cost, m.created_at,
                   b.number AS base_version, b.lang AS base_lang, c.number AS created_version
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
        translation_cost = translation_cost_totals(conn, doc_id).get(doc_id, NO_COST)
        extra_total = extra_cost_totals(conn, doc_id).get(doc_id, NO_COST)
        extra_costs = [
            {**dict(r), "cost": json.loads(r["cost"])}
            for r in conn.execute(
                "SELECT kind, note, cost, created_at FROM extra_costs WHERE document_id = ? ORDER BY id", (doc_id,)
            )
        ]
        # この文書の版にある、利用者が名前で指定した言語
        languages = [
            dict(r)
            for r in conn.execute(
                "SELECT code, label, page, slide, figure FROM languages"
                " WHERE code IN (SELECT DISTINCT lang FROM versions WHERE document_id = ?) ORDER BY created_at",
                (doc_id,),
            )
        ]
        page_numbers = [
            r["number"]
            for r in conn.execute("SELECT number FROM page_images WHERE document_id = ? ORDER BY number", (doc_id,))
        ]

    doc = summary(doc, add_totals(add_totals(chat_cost, translation_cost), extra_total))
    doc.update(
        conversion_cost=conversion_cost,
        lang_cost=lang_cost,
        chat_usd=round(chat_cost[0], 6),
        chat_jpy=round(chat_cost[1], 2),
        translation_usd=round(translation_cost[0], 6),
        translation_jpy=round(translation_cost[1], 2),
        version_count=sum(1 for v in versions if not v["lang"]),
        current_version=current["number"],
        updated_at=max(v["created_at"] for v in versions),
        text=current["text"],
        versions=versions,
        messages=messages,
        translations=translations,
        page_images=page_numbers,
        extra_costs=extra_costs,
        languages=languages,
    )
    return doc


# ---------------------------------------------------------------- 名前で指定した言語


def save_language(code: str, label: str, page: str, slide: str, figure: str) -> dict:
    """言語の形を保存して、保存されている形を返す。同じ言語がもうあれば、前の形のまま
    （前に作った版の区切りの行と形をそろえるため）。"""
    with connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO languages (code, label, page, slide, figure, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (code, label, page, slide, figure, now()),
        )
        row = conn.execute("SELECT code, label, page, slide, figure FROM languages WHERE code = ?", (code,)).fetchone()
    return dict(row)


def get_language(code: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT code, label, page, slide, figure FROM languages WHERE code = ?", (code,)).fetchone()
    return dict(row) if row else None


def list_languages() -> list[dict]:
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT code, label, page, slide, figure FROM languages ORDER BY created_at")]


def get_language_name(name: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT result FROM language_names WHERE name = ?", (name,)).fetchone()
    return json.loads(row["result"]) if row else None


def save_language_name(name: str, result: dict) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO language_names (name, result, created_at) VALUES (?, ?, ?)",
            (name, json.dumps(result, ensure_ascii=False), now()),
        )


def add_extra_cost(doc_id: int, kind: str, note: str, cost: dict) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO extra_costs (document_id, kind, note, cost, created_at) VALUES (?, ?, ?, ?, ?)",
            (doc_id, kind, note, json.dumps(cost), now()),
        )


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
            "SELECT id, lang, number, text FROM versions WHERE id = ? AND document_id = ?", (version_id, doc_id)
        ).fetchone()
    return dict(row) if row else None


def set_source_lang(doc_id: int, lang: str) -> bool:
    """原文の言語を直す（判定が外れたとき）。文書がなければ False。"""
    with connect() as conn:
        return conn.execute("UPDATE documents SET source_lang = ? WHERE id = ?", (lang, doc_id)).rowcount > 0


def set_current_version(doc_id: int, version_id: int) -> bool:
    with connect() as conn:
        row = conn.execute(
            "SELECT lang FROM versions WHERE id = ? AND document_id = ?", (version_id, doc_id)
        ).fetchone()
        if row:
            make_current(conn, doc_id, version_id, row["lang"])
    return bool(row)


def lineage(conn, version_id: int) -> set[int]:
    """その版と、もとになった版をさかのぼった id の集まり。

    言語の境目で止める（翻訳の版の流れに、原文を直したときのやりとりを混ぜない）。
    """
    ids: set[int] = set()
    current: int | None = version_id
    lang: str | None = None
    while current is not None and current not in ids:
        row = conn.execute("SELECT parent_id, lang FROM versions WHERE id = ?", (current,)).fetchone()
        if row is None or (lang is not None and row["lang"] != lang):
            break
        lang = row["lang"]
        ids.add(current)
        current = row["parent_id"]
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
            lang = version_lang(conn, base_version_id)
            new_version_id = conn.execute(
                "INSERT INTO versions (document_id, lang, number, parent_id, origin, instruction, text, created_at)"
                " VALUES (?, ?, ?, ?, 'chat', ?, ?, ?)",
                (doc_id, lang, next_number(conn, doc_id, lang), base_version_id, instruction, new_text, created),
            ).lastrowid
            make_current(conn, doc_id, new_version_id, lang)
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
        lang = version_lang(conn, base_version_id)
        version_id = conn.execute(
            "INSERT INTO versions (document_id, lang, number, parent_id, origin, instruction, text, created_at)"
            " VALUES (?, ?, ?, ?, 'edit', ?, ?, ?)",
            (doc_id, lang, next_number(conn, doc_id, lang), base_version_id, where, new_text, now()),
        ).lastrowid
        make_current(conn, doc_id, version_id, lang)
    return version_id


def record_rest(doc_id: int, base_version_id: int, text: str, what: str, cost: dict | None = None) -> int:
    """途中までの版の、残りを変換（翻訳）した版を、同じ言語に作って「使う版」にし、その id を返す。

    変換の料金は add_extra_cost で別に残す。翻訳の料金は cost で、この版に付ける。
    """
    with connect() as conn:
        lang = version_lang(conn, base_version_id)
        version_id = conn.execute(
            "INSERT INTO versions (document_id, lang, number, parent_id, origin, instruction, text, cost, created_at)"
            " VALUES (?, ?, ?, ?, 'rest', ?, ?, ?, ?)",
            (
                doc_id,
                lang,
                next_number(conn, doc_id, lang),
                base_version_id,
                what,
                text,
                json.dumps(cost) if cost else None,
                now(),
            ),
        ).lastrowid
        make_current(conn, doc_id, version_id, lang)
    return version_id


def record_translation(doc_id: int, source_version_id: int, lang: str, text: str, cost: dict) -> int:
    """翻訳を、その言語の新しい版にして「使う版」にし、その id を返す。親は元にした原文の版。"""
    if not lang:
        raise ValueError("翻訳の言語がありません")
    with connect() as conn:
        if version_lang(conn, source_version_id):
            raise ValueError("翻訳のもとは原文の版にしてください")
        version_id = conn.execute(
            "INSERT INTO versions (document_id, lang, number, parent_id, origin, text, cost, created_at)"
            " VALUES (?, ?, ?, ?, 'translate', ?, ?, ?)",
            (doc_id, lang, next_number(conn, doc_id, lang), source_version_id, text, json.dumps(cost), now()),
        ).lastrowid
        make_current(conn, doc_id, version_id, lang)
    return version_id


def delete_document(doc_id: int) -> bool:
    """文書を、すべての版・やりとりと一緒に消す（元に戻せない）。"""
    with connect() as conn:
        # versions・messages は外部キーの ON DELETE CASCADE で一緒に消える
        deleted = conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,)).rowcount
        # 残りのページを変換するために残していた仕事も消す
        left = [r["id"] for r in conn.execute("SELECT id FROM jobs WHERE document_id = ?", (doc_id,))]
        conn.execute("DELETE FROM jobs WHERE document_id = ?", (doc_id,))
    for job_id in left:
        shutil.rmtree(job_dir(job_id), ignore_errors=True)
    # 番号は使い回されるので、元のファイルと音声も必ず消す（別の文書のものとして出さないように）
    original_path(doc_id).unlink(missing_ok=True)
    shutil.rmtree(AUDIO_DIR / str(doc_id), ignore_errors=True)
    return deleted > 0


# ---------------------------------------------------------------- 変換の仕事（通常の変換と、ゆっくり変換）

JOBS_DIR = DATA_DIR / "jobs"
JOB_FIELDS = (
    "id, source_name, suffix, model, status, batch_id, total, done, error, document_id, created_at, updated_at, mode, options"
)


def job_dir(job_id: str) -> Path:
    return JOBS_DIR / job_id


def create_job(
    job_id: str, source_name: str, suffix: str, model: str, mode: str = "batch", options: dict | None = None
) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO jobs (id, source_name, suffix, model, status, created_at, updated_at, mode, options)"
            " VALUES (?, ?, ?, ?, 'preparing', ?, ?, ?, ?)",
            (job_id, source_name, suffix, model, now(), now(), mode, json.dumps(options or {})),
        )


def update_job(job_id: str, **fields) -> None:
    fields["updated_at"] = now()
    columns = ", ".join(f"{k} = ?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE jobs SET {columns} WHERE id = ?", (*fields.values(), job_id))


def advance_job(job_id: str, **fields) -> None:
    """仕事を進めたときの書き込み。取り消されていれば（canceling）何も変えない。

    確かめるのと書き込むのを 1 回で行う。分けると、その間に届いた取り消しを上書きしてしまう。
    """
    fields["updated_at"] = now()
    columns = ", ".join(f"{k} = ?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE jobs SET {columns} WHERE id = ? AND status != 'canceling'", (*fields.values(), job_id))


def _job(row) -> dict:
    job = dict(row)
    job["options"] = json.loads(job["options"]) if job["options"] else {}
    return job


def get_job(job_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute(f"SELECT {JOB_FIELDS} FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return _job(row) if row else None


def list_jobs(statuses: tuple[str, ...]) -> list[dict]:
    marks = ", ".join("?" for _ in statuses)
    with connect() as conn:
        rows = conn.execute(
            f"SELECT {JOB_FIELDS} FROM jobs WHERE status IN ({marks}) ORDER BY created_at", statuses
        ).fetchall()
    return [_job(r) for r in rows]


def rest_jobs(doc_id: int) -> list[dict]:
    """その文書の、途中までで保存して残りを変換（翻訳）できる（またはしている途中の）仕事。新しいものが先。"""
    with connect() as conn:
        rows = conn.execute(
            f"SELECT {JOB_FIELDS} FROM jobs WHERE mode = 'now' AND document_id = ? AND done < total"
            " ORDER BY created_at DESC",
            (doc_id,),
        ).fetchall()
    found = [_job(r) for r in rows]
    return [j for j in found if j["options"].get("version_id") and job_dir(j["id"]).exists()]


def audio_path(doc_id: int, version_id: int) -> Path:
    return AUDIO_DIR / str(doc_id) / f"{version_id}.mp3"


def save_audio(doc_id: int, version_id: int, mp3: Path, info: dict) -> None:
    """版の音声ファイルを置く（mp3 は作り終えたファイル。動かして置く）。info は長さなど（list_audio で返す）。"""
    path = audio_path(doc_id, version_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(mp3, path)
    meta = path.with_suffix(".json")
    tmp = meta.with_name(meta.name + ".tmp")
    tmp.write_text(json.dumps({**info, "version_id": version_id, "created_at": now()}, ensure_ascii=False))
    tmp.replace(meta)


def list_audio(doc_id: int) -> list[dict]:
    """その文書の、音声ファイルのある版（save_audio の info に version_id・created_at・bytes を足したもの）。"""
    found = []
    for meta in sorted((AUDIO_DIR / str(doc_id)).glob("*.json")):
        mp3 = meta.with_suffix(".mp3")
        if mp3.is_file():
            found.append({**json.loads(meta.read_text()), "bytes": mp3.stat().st_size})
    return found


def speech_jobs(doc_id: int) -> list[dict]:
    """その文書の、音声ファイルを作る仕事（進めている途中・止まっている・失敗した・途中までで終えたもの）。新しいものが先。"""
    with connect() as conn:
        rows = conn.execute(
            f"SELECT {JOB_FIELDS} FROM jobs WHERE mode = 'now' AND document_id = ? ORDER BY created_at DESC", (doc_id,)
        ).fetchall()
    found = [_job(r) for r in rows if "speech" in json.loads(r["options"] or "{}")]
    # 終えたもの（done）は、残りを作れるもの（job の置き場所が残っているもの）だけ
    return [j for j in found if j["status"] != "done" or job_dir(j["id"]).exists()]


def active_translation(doc_id: int, lang: str) -> dict | None:
    """その文書・言語の、進めている途中（止まっている・失敗したものを含む）の翻訳の仕事。"""
    for j in list_jobs(("preparing", "running", "paused", "saving", "canceling", "error")):
        spec = j["options"].get("translate")
        if j["mode"] == "now" and spec and spec["doc_id"] == doc_id and spec["lang"] == lang:
            return j
    return None


def delete_job(job_id: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    shutil.rmtree(job_dir(job_id), ignore_errors=True)
