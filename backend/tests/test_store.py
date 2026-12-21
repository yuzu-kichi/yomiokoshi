"""保存のしくみ（store）のテスト。版の言語（翻訳）と、前からある DB の移し替えを確かめる。

LLM は呼ばない。データは一時フォルダに作るので、ふだんの変換結果には触らない。
"""

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# store を読む前に、保存場所をテスト用にする（ほかのテストが先に決めていれば、それに従う）
_TMP = tempfile.TemporaryDirectory(prefix="yomiokoshi-store-test-")
os.environ.setdefault("YOMIOKOSHI_DATA_DIR", str(Path(_TMP.name) / "data"))

import store  # noqa: E402

COST = {"usd": 0.01, "jpy": 1.5}

# 言語を足す前の作り（2026-12-20 まで）
OLD_SCHEMA = """
CREATE TABLE documents (
    id INTEGER PRIMARY KEY, source_name TEXT NOT NULL, filename TEXT NOT NULL, pages INTEGER,
    page_unit TEXT NOT NULL, thumbnail BLOB, conversion_cost TEXT NOT NULL, conversion_seconds REAL,
    current_version_id INTEGER, created_at TEXT NOT NULL
);
CREATE TABLE versions (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    number INTEGER NOT NULL, parent_id INTEGER REFERENCES versions(id), origin TEXT NOT NULL,
    instruction TEXT, text TEXT NOT NULL, created_at TEXT NOT NULL,
    UNIQUE (document_id, number)
);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    role TEXT NOT NULL, content TEXT NOT NULL,
    base_version_id INTEGER REFERENCES versions(id), created_version_id INTEGER REFERENCES versions(id),
    cost TEXT, created_at TEXT NOT NULL
);
"""


class StoreTestBase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=_TMP.name))
        patches = [
            mock.patch.object(store, "DATA_DIR", self.dir),
            mock.patch.object(store, "DB_PATH", self.dir / "yomiokoshi.sqlite3"),
            mock.patch.object(store, "ORIGINALS_DIR", self.dir / "originals"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def new_document(self, text="1ページ目（全1ページ）\n\n本文") -> int:
        store.init()
        return store.create_document("a.pdf", "a.txt", 1, "ページ", None, COST, text)

    def versions(self, doc_id):
        return {(v["lang"], v["number"]): v for v in store.get_document(doc_id)["versions"]}


class TranslationVersionTest(StoreTestBase):
    def test_translation_is_a_separate_line_of_versions(self):
        doc_id = self.new_document()
        source_id = store.get_document(doc_id)["current_version_id"]
        en_id = store.record_translation(doc_id, source_id, "en", "Page 1 of 1\n\nBody", COST)

        doc = store.get_document(doc_id)
        en = self.versions(doc_id)[("en", 1)]
        self.assertEqual(en["id"], en_id)
        self.assertEqual(en["origin"], "translate")
        self.assertEqual((en["parent_number"], en["parent_lang"]), (1, ""))
        self.assertEqual(en["cost"], COST)
        # 原文の使う版と本文は変わらない
        self.assertEqual(doc["current_version_id"], source_id)
        self.assertEqual(doc["text"], "1ページ目（全1ページ）\n\n本文")
        self.assertEqual(doc["version_count"], 1)
        self.assertEqual(
            doc["translations"], [{"lang": "en", "current_version_id": en_id, "current_version": 1, "text": "Page 1 of 1\n\nBody"}]
        )

    def test_numbers_are_counted_per_language(self):
        doc_id = self.new_document()
        source_id = store.get_document(doc_id)["current_version_id"]
        en1 = store.record_translation(doc_id, source_id, "en", "one", COST)
        en2 = store.record_chat(doc_id, en1, "shorter", "done", COST, "one (short)")
        src2 = store.record_edit(doc_id, source_id, "1ページ目", "直した本文")
        zh1 = store.record_translation(doc_id, src2, "zh-Hans", "一", COST)

        v = self.versions(doc_id)
        self.assertEqual(v[("en", 2)]["id"], en2)
        self.assertEqual(v[("", 2)]["id"], src2)
        self.assertEqual(v[("zh-Hans", 1)]["id"], zh1)
        self.assertEqual((v[("zh-Hans", 1)]["parent_number"], v[("zh-Hans", 1)]["parent_lang"]), (2, ""))
        doc = store.get_document(doc_id)
        self.assertEqual(doc["current_version"], 2)  # 原文は手で直した第 2 版
        current = {t["lang"]: t["current_version"] for t in doc["translations"]}
        self.assertEqual(current, {"en": 2, "zh-Hans": 1})

    def test_choosing_a_translation_version_keeps_the_source_choice(self):
        doc_id = self.new_document()
        source_id = store.get_document(doc_id)["current_version_id"]
        en1 = store.record_translation(doc_id, source_id, "en", "one", COST)
        store.record_chat(doc_id, en1, "fix", "done", COST, "one fixed")
        self.assertTrue(store.set_current_version(doc_id, en1))
        doc = store.get_document(doc_id)
        self.assertEqual(doc["translations"][0]["current_version_id"], en1)
        self.assertEqual(doc["current_version_id"], source_id)

    def test_chat_history_stops_at_the_language_boundary(self):
        doc_id = self.new_document()
        source_id = store.get_document(doc_id)["current_version_id"]
        src2 = store.record_chat(doc_id, source_id, "原文の指示", "原文の返事", COST, "原文 2")
        en1 = store.record_translation(doc_id, src2, "en", "source 2 in English", COST)
        store.record_chat(doc_id, en1, "english instruction", "english reply", COST, "fixed")
        en2 = store.get_document(doc_id)["translations"][0]["current_version_id"]

        history = store.recent_messages(doc_id, en2, 10)
        self.assertEqual([m["content"] for m in history], ["english instruction", "english reply"])
        # 原文の側は、原文のやりとりだけ
        self.assertEqual([m["content"] for m in store.recent_messages(doc_id, src2, 10)], ["原文の指示", "原文の返事"])

    def test_translation_cost_is_in_the_totals(self):
        doc_id = self.new_document()
        source_id = store.get_document(doc_id)["current_version_id"]
        store.record_translation(doc_id, source_id, "en", "one", {"usd": 0.02, "jpy": 3.0})
        doc = store.get_document(doc_id)
        self.assertEqual(doc["translation_jpy"], 3.0)
        self.assertAlmostEqual(doc["total_jpy"], 1.5 + 3.0)
        listed = next(d for d in store.list_documents() if d["id"] == doc_id)
        self.assertAlmostEqual(listed["total_jpy"], 1.5 + 3.0)
        self.assertEqual(listed["version_count"], 1)

    def test_translation_needs_a_language_and_a_source_version(self):
        doc_id = self.new_document()
        source_id = store.get_document(doc_id)["current_version_id"]
        with self.assertRaises(ValueError):
            store.record_translation(doc_id, source_id, "", "x", COST)
        en1 = store.record_translation(doc_id, source_id, "en", "one", COST)
        with self.assertRaises(ValueError):
            store.record_translation(doc_id, en1, "zh-Hans", "x", COST)

    def test_delete_removes_translations(self):
        doc_id = self.new_document()
        source_id = store.get_document(doc_id)["current_version_id"]
        store.record_translation(doc_id, source_id, "en", "one", COST)
        self.assertTrue(store.delete_document(doc_id))
        with store.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM translations").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM versions").fetchone()[0], 0)


class MigrationTest(StoreTestBase):
    def make_old_db(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.dir / "yomiokoshi.sqlite3")
        conn.executescript(OLD_SCHEMA)
        conn.execute(
            "INSERT INTO documents VALUES (1, 'a.pdf', 'a.txt', 1, 'ページ', NULL, ?, NULL, 2, '2026-12-01T00:00:00+09:00')",
            (json.dumps(COST),),
        )
        conn.execute("INSERT INTO versions VALUES (1, 1, 1, NULL, 'convert', NULL, '第1版', '2026-12-01T00:00:00+09:00')")
        conn.execute("INSERT INTO versions VALUES (2, 1, 2, 1, 'chat', '短く', '第2版', '2026-12-02T00:00:00+09:00')")
        conn.execute("INSERT INTO messages VALUES (1, 1, 'user', '短く', 1, NULL, NULL, '2026-12-02T00:00:00+09:00')")
        conn.execute(
            "INSERT INTO messages VALUES (2, 1, 'assistant', '直しました', 1, 2, ?, '2026-12-02T00:00:00+09:00')",
            (json.dumps(COST),),
        )
        conn.commit()
        conn.close()

    def test_old_versions_become_the_source_language(self):
        self.make_old_db()
        store.init()

        doc = store.get_document(1)
        self.assertEqual([(v["lang"], v["number"], v["origin"]) for v in doc["versions"]], [("", 1, "convert"), ("", 2, "chat")])
        self.assertEqual((doc["current_version"], doc["text"]), (2, "第2版"))
        self.assertEqual([m["created_version"] for m in doc["messages"]], [None, 2])
        self.assertEqual(doc["translations"], [])
        # 移す前の DB を写してある
        backups = list(self.dir.glob("yomiokoshi.sqlite3.bak-*"))
        self.assertEqual(len(backups), 1)
        with sqlite3.connect(backups[0]) as conn:
            self.assertNotIn("lang", {r[1] for r in conn.execute("PRAGMA table_info(versions)")})
        with store.connect() as conn:
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        # 移したあとは、翻訳も足せる
        store.record_translation(1, 2, "en", "version 2", COST)
        self.assertEqual(store.get_document(1)["translations"][0]["current_version"], 1)

    def test_migration_runs_only_once(self):
        self.make_old_db()
        store.init()
        store.init()
        self.assertEqual(len(list(self.dir.glob("yomiokoshi.sqlite3.bak-*"))), 1)

    def test_new_database_needs_no_migration(self):
        store.init()
        self.assertEqual(list(self.dir.glob("yomiokoshi.sqlite3.bak-*")), [])
        with store.connect() as conn:
            self.assertIn("lang", {r["name"] for r in conn.execute("PRAGMA table_info(versions)")})


if __name__ == "__main__":
    unittest.main()
