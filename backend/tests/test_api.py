"""API を一通り動かすテスト。LLM は偽物（fake_llm）なので、お金はかからない。

動かし方（backend のコンテナの中で）：
    docker compose exec backend python -m unittest discover -s tests -t . -v

samples の PDF・Word・Excel を使うテスト（SampleTest）は、samples が見えるときだけ動く。
compose のコンテナには samples をつないでいないので、使い捨てのコンテナでつないで動かす：
    docker run --rm -v "$PWD/backend:/app" -v "$PWD/samples:/samples:ro" -w /app \
        --entrypoint /opt/venv/bin/python yomiokoshi-backend -m unittest discover -s tests -t .

データは一時フォルダに作るので、ふだんの変換結果には触らない。
Word・PowerPoint の変換（LibreOffice）と文字の読み取り（NDLOCR-Lite）は本物を使う。
"""

import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

# ---- ここから下の import より前に、保存場所とモデルの一覧をテスト用にする
_TMP = tempfile.TemporaryDirectory(prefix="yomiokoshi-test-")
os.environ["YOMIOKOSHI_DATA_DIR"] = str(Path(_TMP.name) / "data")
os.environ["YOMIOKOSHI_PREP_DIR"] = str(Path(_TMP.name) / "prep")
MODELS_YAML = Path(_TMP.name) / "models.yaml"
MODELS_YAML.write_text(
    """
models:
  - id: model-a
    provider: anthropic
    label: モデル A
    usd_per_1m_tokens: {input: 2.0, output: 10.0, cache_read: 0.1, cache_write: 2.5}
  - id: model-b
    provider: anthropic
    label: モデル B
    usd_per_1m_tokens: {input: 4.0, output: 20.0}
  - id: model-nobatch
    provider: anthropic
    label: ゆっくりなしのモデル
    batch: false
    usd_per_1m_tokens: {input: 0, output: 0}
  - id: model-off
    provider: anthropic
    label: 止めたモデル
    enabled: false
    usd_per_1m_tokens: {input: 1.0, output: 1.0}
  - id: model-hidden
    provider: anthropic
    label: 料金だけのモデル
    hidden: true
    usd_per_1m_tokens: {input: 1.0, output: 1.0}
""",
    encoding="utf-8",
)
os.environ["YOMIOKOSHI_MODELS_FILE"] = str(MODELS_YAML)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
import jobs  # noqa: E402
import llm  # noqa: E402
from tests.fake_llm import INPUT_TOKENS, OUTPUT_TOKENS, FakeProvider  # noqa: E402

FAKE = FakeProvider()
llm._PROVIDERS["anthropic"] = FAKE
llm._KEY_CHECKERS = {"anthropic": FAKE, "openai": FAKE, "gemini": FAKE}
api.POLL_SECONDS = 3600  # ゆっくり変換の確認は、テストの中で直接呼ぶ

HTML = "<html><head><title>テスト</title></head><body><h1>見出し</h1><p>本文です。</p></body></html>".encode()


def usd(model_in: float, model_out: float, discount: float = 1.0) -> float:
    return round((INPUT_TOKENS * model_in + OUTPUT_TOKENS * model_out) / 1_000_000 * discount, 6)


def make_png() -> bytes:
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (800, 400), "white")
    ImageDraw.Draw(image).rectangle((100, 100, 700, 300), outline="black", width=4)
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


def make_pptx() -> bytes:
    from pptx import Presentation

    prs = Presentation()
    for title in ("1 枚目の題", "2 枚目の題"):
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = "本文の行"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(api.app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.__exit__(None, None, None)

    def setUp(self) -> None:
        FAKE.reset()

    # ---- 呼び出しの手伝い

    def convert(self, name="doc.html", data=HTML, **form):
        return self.client.post("/api/convert", files={"file": (name, data)}, data=form)

    def convert_ok(self, **kw) -> dict:
        r = self.convert(**kw)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    # ---- 設定・キー

    def test_config_lists_enabled_visible_models_default_first(self):
        c = self.client.get("/api/config").json()
        self.assertEqual([m["id"] for m in c["models"]], ["model-a", "model-b", "model-nobatch"])
        self.assertEqual([m["batch"] for m in c["models"]], [True, True, False])

    def test_keys(self):
        keys = {k["provider"]: k for k in self.client.get("/api/keys").json()}
        self.assertEqual(keys["anthropic"]["status"], "ok")
        self.assertTrue(keys["anthropic"]["in_use"])
        FAKE.key_status = "invalid"
        keys = {k["provider"]: k for k in self.client.get("/api/keys").json()}
        self.assertEqual(keys["anthropic"]["status"], "invalid")

    # ---- 画面から API キーを入れ直す

    LOCAL = {"Origin": "http://localhost:5180"}

    def put_key(self, provider, key, headers=None):
        """この PC で開いた画面（localhost:5180）から送ったことにする"""
        client = TestClient(api.app, base_url="http://localhost:5180")
        return client.put(f"/api/keys/{provider}", json={"key": key}, headers=self.LOCAL if headers is None else headers)

    ENV_FILE = Path(_TMP.name) / "home" / ".env"

    def _keep_env(self, *names):
        """テストで変える環境変数を、終わったら元に戻す。.env はテスト用の一時フォルダに作る"""
        saved = {n: os.environ.get(n) for n in (*names, "YOMIOKOSHI_ENV_FILE", "YOMIOKOSHI_FRONTEND_BIND")}

        def restore():
            for n, v in saved.items():
                if v is None:
                    os.environ.pop(n, None)
                else:
                    os.environ[n] = v
            self.ENV_FILE.unlink(missing_ok=True)

        self.addCleanup(restore)
        self.ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
        self.ENV_FILE.write_text("YOMIOKOSHI_FRONTEND_PORT=5190\nANTHROPIC_API_KEY=sk-ant-before\nUSD_JPY=145\n", encoding="utf-8")
        os.environ["YOMIOKOSHI_ENV_FILE"] = str(self.ENV_FILE)
        os.environ.pop("YOMIOKOSHI_FRONTEND_BIND", None)

    def test_save_key_shows_only_hint(self):
        self._keep_env("ANTHROPIC_API_KEY")
        key = "sk-ant-" + "x" * 40 + "AbCd"
        r = self.put_key("anthropic", f"  {key}\n")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn(key, r.text)  # キーそのものは返さない
        keys = {k["provider"]: k for k in r.json()}
        self.assertEqual(keys["anthropic"]["hint"], "sk-ant-…AbCd")
        self.assertEqual(os.environ["ANTHROPIC_API_KEY"], key)
        self.assertEqual(self.ENV_FILE.stat().st_mode & 0o777, 0o600)  # 持ち主だけが読める
        # .env のキーの行だけを書き換え、ほかの行は残す
        self.assertEqual(
            self.ENV_FILE.read_text(encoding="utf-8").splitlines(),
            ["YOMIOKOSHI_FRONTEND_PORT=5190", "USD_JPY=145", f"ANTHROPIC_API_KEY={key}"],
        )
        self.assertTrue(self.client.get("/api/config").json()["keys_editable"])

    def test_save_key_rejected_keeps_old(self):
        self._keep_env("ANTHROPIC_API_KEY")
        os.environ["ANTHROPIC_API_KEY"] = "sk-ant-" + "o" * 40 + "OLD1"
        FAKE.key_status = "invalid"
        r = self.put_key("anthropic", "sk-ant-" + "n" * 40 + "NEW1")
        self.assertEqual(r.status_code, 400)
        self.assertIn("保存していません", r.json()["detail"])
        self.assertTrue(os.environ["ANTHROPIC_API_KEY"].endswith("OLD1"))
        self.assertIn("ANTHROPIC_API_KEY=sk-ant-before", self.ENV_FILE.read_text(encoding="utf-8"))

    def test_save_key_bad_form(self):
        self._keep_env("ANTHROPIC_API_KEY", "OPENAI_API_KEY")
        for provider, key in [("anthropic", "abc"), ("openai", "sk-ant-" + "x" * 40), ("gemini", "AIza bad key with spaces")]:
            with self.subTest(provider=provider):
                r = self.put_key(provider, key)
                self.assertEqual(r.status_code, 400)
        self.assertEqual(self.put_key("other", "x").status_code, 404)

    def test_save_key_refused_from_elsewhere(self):
        self._keep_env("ANTHROPIC_API_KEY")
        key = "sk-ant-" + "x" * 40 + "AbCd"
        # よそのサイトのページから・Origin なし
        for headers in [{"Origin": "https://evil.example"}, {}]:
            self.assertEqual(self.put_key("anthropic", key, headers).status_code, 403)
        # LAN に公開しているとき
        os.environ["YOMIOKOSHI_FRONTEND_BIND"] = "0.0.0.0"
        self.assertEqual(self.put_key("anthropic", key).status_code, 403)
        self.assertFalse(self.client.get("/api/config").json()["keys_editable"])
        # .env の場所が分からないとき（開発用の起動）
        os.environ.pop("YOMIOKOSHI_FRONTEND_BIND")
        os.environ.pop("YOMIOKOSHI_ENV_FILE")
        self.assertEqual(self.put_key("anthropic", key).status_code, 403)
        self.assertFalse(self.client.get("/api/config").json()["keys_editable"])
        self.assertIn("ANTHROPIC_API_KEY=sk-ant-before", self.ENV_FILE.read_text(encoding="utf-8"))

    # ---- 見積もり（LLM は呼ばない）

    def test_estimate_has_price_per_model(self):
        r = self.client.post("/api/estimate", files={"file": ("doc.html", HTML)})
        self.assertEqual(r.status_code, 200, r.text)
        e = r.json()
        self.assertEqual(set(e["by_model"]), {"model-a", "model-b", "model-nobatch"})
        self.assertEqual(e["jpy_low"], e["by_model"]["model-a"]["jpy_low"])
        # モデル B は入力も出力も A の 2 倍の料金
        self.assertAlmostEqual(e["by_model"]["model-b"]["usd_high"], e["by_model"]["model-a"]["usd_high"] * 2, places=3)
        self.assertEqual(FAKE.calls, [])

    # ---- すぐ返事を待つ変換

    def test_convert_html_uses_default_model(self):
        body = self.convert_ok()
        self.assertEqual(body["cost"]["model"], "model-a")
        self.assertAlmostEqual(body["cost"]["usd"], usd(2.0, 10.0))
        self.assertIn("【model-a】", body["document"]["text"])
        self.assertEqual(body["document"]["conversion_cost"]["model"], "model-a")

    def test_convert_with_chosen_model(self):
        body = self.convert_ok(model="model-b")
        self.assertEqual(body["cost"]["model"], "model-b")
        self.assertAlmostEqual(body["cost"]["usd"], usd(4.0, 20.0))
        self.assertTrue(all(c["model"] == "model-b" for c in FAKE.calls))

    def test_convert_rejects_unusable_models(self):
        for model in ("model-off", "model-hidden", "no-such-model"):
            with self.subTest(model=model):
                self.assertEqual(self.convert(model=model).status_code, 400)
        self.assertEqual(FAKE.calls, [])

    def test_convert_image_runs_ocr_and_llm(self):
        body = self.convert_ok(name="page.png", data=make_png())
        self.assertEqual(len(FAKE.calls), 1)
        self.assertTrue(any(part.get("type") == "image" for part in FAKE.calls[0]["content"]))
        self.assertIn("【model-a】", body["document"]["text"])

    def test_convert_pptx_one_request_per_slide(self):
        body = self.convert_ok(name="slides.pptx", data=make_pptx())
        self.assertEqual(len(FAKE.calls), 2)
        self.assertIn("1枚目", body["document"]["text"])
        self.assertIn("2枚目", body["document"]["text"])


    # ---- エラーの見分け（画面は状態コードで案内を変える）

    def test_llm_errors_become_status_codes(self):
        cases = [
            (llm.MissingKeyError(), 503),
            (llm.CreditError("残高"), 402),
            (llm.KeyRejectedError("キー"), 502),
            (llm.RateLimitError("上限"), 429),
            (llm.UnavailableError("混雑"), 503),
            (llm.LLMError("そのほか"), 502),
        ]
        for error, status in cases:
            with self.subTest(error=type(error).__name__):
                FAKE.fail = error
                r = self.convert()
                self.assertEqual(r.status_code, status, r.text)

    # ---- チャット

    def test_chat_makes_new_version_with_chosen_model(self):
        doc = self.convert_ok()["document"]
        FAKE.chat_edits = [{"old": "読み上げ用にしました", "new": "直した文です"}]
        r = self.client.post(f"/api/documents/{doc['id']}/chat", json={"instruction": "直して", "model": "model-b"})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertTrue(body["changed"])
        self.assertIn("直した文です", body["document"]["text"])
        self.assertEqual(len(body["document"]["versions"]), 2)
        self.assertEqual(body["cost"]["model"], "model-b")
        self.assertTrue(FAKE.calls[-1]["structured"])

    def test_chat_question_does_not_change_text(self):
        doc = self.convert_ok()["document"]
        r = self.client.post(f"/api/documents/{doc['id']}/chat", json={"instruction": "何ページ？"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()["changed"])

    def chat(self, doc_id: int, instruction: str, edits: list | None = None, **body) -> dict:
        FAKE.chat_edits = edits or []
        r = self.client.post(f"/api/documents/{doc_id}/chat", json={"instruction": instruction, **body})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["document"]

    def sent_transcript(self) -> str:
        """直前のチャットで LLM に渡した「直近のやりとり」と新しい指示の部分"""
        return FAKE.calls[-1]["content"][1]["text"]

    def test_chat_history_follows_the_chosen_version(self):
        doc = self.convert_ok()["document"]
        v1 = doc["current_version_id"]
        # 第 1 版から「短く」で第 2 版を作り、第 2 版で質問する
        self.chat(doc["id"], "指示A：短く", [{"old": "読み上げ用にしました", "new": "短い文"}])
        self.chat(doc["id"], "質問B：何ページ？")
        self.assertIn("指示A：短く", self.sent_transcript())

        # 第 1 版に戻って直すときは、第 2 版を作ったやりとりも、第 2 版での質問も渡さない
        self.client.put(f"/api/documents/{doc['id']}/current-version", json={"version_id": v1})
        self.chat(doc["id"], "指示C：詳しく")
        sent = self.sent_transcript()
        self.assertNotIn("指示A", sent)
        self.assertNotIn("質問B", sent)
        self.assertTrue(sent.startswith("利用者の新しい指示：指示C：詳しく"))  # やりとりはまだない

        # 版を指定して第 2 版を直すときは、第 2 版に至る流れ（第 1 版でのやりとりを含む）を渡す
        v2 = next(v["id"] for v in self.client.get(f"/api/documents/{doc['id']}").json()["versions"] if v["number"] == 2)
        self.chat(doc["id"], "指示D", version_id=v2)
        sent = self.sent_transcript()
        for said in ["指示A：短く", "質問B", "指示C：詳しく"]:
            self.assertIn(said, sent)
        # 本文は、指定した第 2 版のもの
        self.assertIn("短い文", FAKE.calls[-1]["content"][0]["text"])

        # 使う版（第 1 版）から続けるときは、第 1 版でのやりとりだけ（第 2 版での「指示D」も渡さない）
        self.chat(doc["id"], "指示E")
        sent = self.sent_transcript()
        self.assertIn("利用者：指示C：詳しく", sent)
        for said in ["指示A", "質問B", "指示D"]:
            self.assertNotIn(said, sent)

    def test_chat_history_is_only_the_last_few_turns(self):
        doc = self.convert_ok()["document"]
        for i in range(5):
            self.chat(doc["id"], f"質問{i}：" + ("長い" * 600 if i == 4 else "短い"))
        self.chat(doc["id"], "最後の指示")
        sent = self.sent_transcript()
        # 直近の 3 往復だけ（質問2〜4）。長い発言は切り詰める
        self.assertNotIn("質問1", sent)
        for i in (2, 3, 4):
            self.assertIn(f"質問{i}", sent)
        self.assertIn("…（以下省略）", sent)
        self.assertLess(len(sent), 1000 + 600)

    # ---- ページを手で直す

    def edit_page(self, doc_id: int, number: int, text: str, **body):
        return self.client.put(f"/api/documents/{doc_id}/pages/{number}/text", json={"text": text, **body})

    def test_edit_page_replaces_only_that_page(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx())["document"]
        before = doc["text"]
        r = self.edit_page(doc["id"], 2, "手で直した 2 枚目\n")
        self.assertEqual(r.status_code, 200, r.text)
        after = r.json()
        # 区切りの行と 1 枚目はそのまま、2 枚目の中身だけが変わる
        first = before.split("2枚目（全2枚）")[0]
        self.assertEqual(after["text"], f"{first}2枚目（全2枚）\n\n手で直した 2 枚目\n")
        self.assertEqual(len(after["versions"]), 2)
        latest = after["versions"][-1]
        self.assertEqual((latest["origin"], latest["instruction"], latest["parent_number"]), ("edit", "2枚目", 1))
        self.assertEqual(after["current_version"], 2)
        self.assertEqual(FAKE.calls[2:], [])  # LLM は呼ばない（変換の 2 回だけ）

    def test_edit_page_without_change_makes_no_version(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx())["document"]
        body = doc["text"].split("1枚目（全2枚）")[1].split("2枚目（全2枚）")[0]
        r = self.edit_page(doc["id"], 1, body)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(r.json()["versions"]), 1)

    def test_edit_page_rejects_bad_requests(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx())["document"]
        self.assertEqual(self.edit_page(doc["id"], 5, "x").status_code, 404)
        self.assertEqual(self.edit_page(doc["id"], 1, "x", version_id=999999).status_code, 404)
        self.assertEqual(self.edit_page(doc["id"], 1, "前\n2枚目（全2枚）\n後").status_code, 400)
        self.assertEqual(self.edit_page(999999, 1, "x").status_code, 404)

    def test_edit_page_zero_is_whole_text_without_pages(self):
        doc = self.convert_ok()["document"]
        r = self.edit_page(doc["id"], 0, "全部書き直した")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["text"], "全部書き直した\n")
        self.assertEqual(r.json()["versions"][-1]["instruction"], "はじめの部分")

    def test_edit_page_on_older_version(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx())["document"]
        v1 = doc["current_version_id"]
        self.edit_page(doc["id"], 1, "一回目")
        r = self.edit_page(doc["id"], 2, "古い版から", version_id=v1)
        after = r.json()
        self.assertNotIn("一回目", after["text"])
        self.assertEqual(after["versions"][-1]["parent_number"], 1)

    # ---- ゆっくり変換

    def start_job(self, job_id: str, **form) -> dict:
        r = self.client.post("/api/jobs", files={"file": ("doc.html", HTML)}, data={"job_id": job_id, **form})
        self.assertEqual(r.status_code, 202, r.text)
        for _ in range(100):  # 準備はサーバーの中で続く
            job = self.client.get(f"/api/jobs/{job_id}").json()
            if job["status"] != "preparing":
                return job
            time.sleep(0.1)
        self.fail("準備が終わりませんでした")

    def test_batch_round_trip_with_chosen_model(self):
        job = self.start_job("job-1", model="model-b")
        self.assertEqual(job["status"], "waiting", job)
        self.assertEqual(jobs.poll_jobs(), ["job-1"])
        job = self.client.get("/api/jobs/job-1").json()
        self.assertEqual(job["status"], "done")
        doc = self.client.get(f"/api/documents/{job['document_id']}").json()
        self.assertEqual(doc["conversion_cost"]["model"], "model-b")
        self.assertTrue(doc["conversion_cost"]["batch"])
        self.assertAlmostEqual(doc["conversion_cost"]["usd"], usd(4.0, 20.0, 0.5))
        self.assertIn("【model-b・ゆっくり】", doc["text"])

    def test_batch_refused_for_model_without_batch(self):
        """batch: false のモデル（Gemini の無料枠など）では、ゆっくり変換を受け付けない（送らない）"""
        r = self.client.post(
            "/api/jobs", files={"file": ("doc.html", HTML)}, data={"job_id": "job-nb", "model": "model-nobatch"}
        )
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn("ゆっくり変換は使えません", r.json()["detail"])
        self.assertEqual(FAKE.batches, {})
        with self.assertRaises(llm.LLMError):
            llm.submit_batch([], model="model-nobatch")

    def test_batch_cancel(self):
        job = self.start_job("job-2")
        self.assertEqual(job["status"], "waiting")
        self.assertEqual(self.client.delete("/api/jobs/job-2").status_code, 204)
        self.assertEqual(FAKE.canceled, ["fakebatch-1"])
        self.assertEqual(self.client.get("/api/jobs/job-2").status_code, 404)

    def test_batch_submit_failure_is_shown(self):
        FAKE.fail = llm.CreditError("残高が足りません。")
        job = self.start_job("job-3")
        self.assertEqual(job["status"], "error")
        self.assertIn("残高が足りません。そのあと、もう一度変換", job["error"])

    # ---- 変換履歴

    def test_delete_document(self):
        doc = self.convert_ok()["document"]
        self.assertEqual(self.client.delete(f"/api/documents/{doc['id']}").status_code, 204)
        self.assertEqual(self.client.get(f"/api/documents/{doc['id']}").status_code, 404)

    # ---- 版・元のファイル・画像・一覧・進み具合

    def test_versions_and_switching(self):
        doc = self.convert_ok()["document"]
        v1 = doc["versions"][0]
        FAKE.chat_edits = [{"old": "読み上げ用にしました", "new": "直した 文です"}]
        doc = self.client.post(f"/api/documents/{doc['id']}/chat", json={"instruction": "直して"}).json()["document"]
        v2 = doc["versions"][1]
        self.assertEqual((doc["current_version"], doc["current_version_id"]), (2, v2["id"]))

        # 使う版を変えずに、ほかの版の本文を見る
        old = self.client.get(f"/api/documents/{doc['id']}/versions/{v1['id']}").json()
        self.assertEqual(old["number"], 1)
        self.assertIn("読み上げ用にしました", old["text"])
        self.assertEqual(self.client.get(f"/api/documents/{doc['id']}").json()["current_version"], 2)

        # 文字数は、空白と改行を除いて数える（見積もりの文字数と同じ数え方）
        for v, text in [(v1, old["text"]), (v2, doc["text"])]:
            self.assertEqual(v["chars"], sum(1 for c in text if not c.isspace()))

        # 使う版を第 1 版に戻すと、本文も第 1 版になり、次のチャットは第 1 版から直す
        r = self.client.put(f"/api/documents/{doc['id']}/current-version", json={"version_id": v1["id"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["current_version"], r.json()["text"]), (1, old["text"]))
        FAKE.chat_edits = [{"old": "読み上げ用にしました", "new": "別の直し"}]
        doc = self.client.post(f"/api/documents/{doc['id']}/chat", json={"instruction": "直して"}).json()["document"]
        self.assertEqual([(v["number"], v["parent_number"]) for v in doc["versions"]], [(1, None), (2, 1), (3, 1)])

        # ない版・ほかの文書の版は 404
        other = self.convert_ok()["document"]
        self.assertEqual(self.client.get(f"/api/documents/{doc['id']}/versions/999999").status_code, 404)
        self.assertEqual(self.client.get(f"/api/documents/{doc['id']}/versions/{other['current_version_id']}").status_code, 404)
        r = self.client.put(f"/api/documents/{doc['id']}/current-version", json={"version_id": other["current_version_id"]})
        self.assertEqual(r.status_code, 404)

    def test_original_thumbnail_and_page_images(self):
        png = make_png()
        doc = self.convert_ok(name="ページ.png", data=png)["document"]
        r = self.client.get(f"/api/documents/{doc['id']}/original")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, png)  # 渡したファイルそのもの
        self.assertIn("filename*=utf-8''%E3%83%9A%E3%83%BC%E3%82%B8.png", r.headers["content-disposition"])

        self.assertEqual(doc["page_images"], [1])
        r = self.client.get(f"/api/documents/{doc['id']}/pages/1")
        self.assertEqual((r.status_code, r.headers["content-type"]), (200, "image/jpeg"))
        self.assertEqual(r.content[:2], b"\xff\xd8")  # JPEG
        self.assertEqual(self.client.get(f"/api/documents/{doc['id']}/pages/2").status_code, 404)

        self.assertTrue(doc["has_thumbnail"])
        r = self.client.get(f"/api/documents/{doc['id']}/thumbnail")
        self.assertEqual((r.status_code, r.content[:8]), (200, b"\x89PNG\r\n\x1a\n"))

        # ページのない形式（HTML）：元のファイルはあるが、ページの画像とサムネイルはない
        html = self.convert_ok()["document"]
        self.assertEqual(self.client.get(f"/api/documents/{html['id']}/original").content, HTML)
        self.assertEqual(html["page_images"], [])
        self.assertEqual(self.client.get(f"/api/documents/{html['id']}/pages/1").status_code, 404)
        self.assertEqual(self.client.get(f"/api/documents/{html['id']}/thumbnail").status_code, 404)

        # ない文書は 404
        for path in ["", "/original", "/thumbnail", "/pages/1"]:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(f"/api/documents/999999{path}").status_code, 404)

    def test_document_list(self):
        first = self.convert_ok(name="一つ目.html")["document"]
        second = self.convert_ok(name="二つ目.png", data=make_png())["document"]
        listed = self.client.get("/api/documents").json()
        ids = [d["id"] for d in listed]
        self.assertLess(ids.index(second["id"]), ids.index(first["id"]))  # 新しい順
        item = next(d for d in listed if d["id"] == second["id"])
        self.assertEqual((item["source_name"], item["filename"]), ("二つ目.png", "二つ目.txt"))
        self.assertEqual((item["pages"], item["page_unit"], item["version_count"], item["current_version"]), (1, "ページ", 1, 1))
        self.assertTrue(item["has_original"])
        self.assertAlmostEqual(item["total_usd"], usd(2.0, 10.0))
        self.assertNotIn("text", item)  # 一覧に本文は入れない

    def test_progress_while_converting(self):
        self.assertEqual(self.client.get("/api/progress/nothing").status_code, 404)
        seen = []
        real_call = FAKE.call

        def call_and_look(*args, **kw):
            # LLM を呼んでいる最中に、画面と同じく進み具合を問い合わせる
            seen.append(self.client.get("/api/progress/job-1").json())
            return real_call(*args, **kw)

        with mock.patch.object(FAKE, "call", side_effect=call_and_look):
            self.convert_ok(name="page.png", data=make_png(), job_id="job-1")
        self.assertEqual(len(seen), 1)
        snap = seen[0]
        self.assertGreaterEqual(snap["current"], 0)
        self.assertLess(snap["current"], len(snap["stages"]))
        self.assertTrue(all(isinstance(s, str) and s for s in snap["stages"]))
        # 終わったら消える
        self.assertEqual(self.client.get("/api/progress/job-1").status_code, 404)

    # ---- 安全：よそのサイトからの書き込み・知らない名前でのアクセスを断る

    def test_writes_from_other_sites_are_refused(self):
        # TestClient の Host は testserver。よみおこし自身のページからなら Origin も同じ
        refused = [
            {"Origin": "https://evil.example"},
            {"Origin": "http://testserver.evil.example"},
            {"Origin": "http://localhost:5180"},  # ポートが違えば別のサイト
            {"Sec-Fetch-Site": "cross-site"},  # Origin がなくても、ブラウザが別のサイトからと付けたもの
            {"Sec-Fetch-Site": "same-site"},
        ]
        for headers in refused:
            with self.subTest(headers=headers):
                r = self.client.post("/api/convert", files={"file": ("doc.html", HTML)}, headers=headers)
                self.assertEqual(r.status_code, 403)
                self.assertIn("ほかのサイト", r.json()["detail"])
        self.assertEqual(FAKE.calls, [])  # LLM は呼んでいない（料金はかからない）

        # 自分のページから・curl などヘッダーのないものは通す
        for headers in [{"Origin": "http://testserver"}, {"Sec-Fetch-Site": "same-origin"}, {}]:
            with self.subTest(headers=headers):
                self.assertEqual(self.convert_ok_with(headers)["document"]["source_name"], "doc.html")

    def test_delete_and_chat_from_other_sites_are_refused(self):
        doc = self.convert_ok()["document"]
        evil = {"Origin": "https://evil.example"}
        r = self.client.post(f"/api/documents/{doc['id']}/chat", json={"instruction": "短く"}, headers=evil)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.client.delete(f"/api/documents/{doc['id']}", headers=evil).status_code, 403)
        self.assertEqual(self.client.get(f"/api/documents/{doc['id']}").json()["version_count"], 1)
        # 読むだけ（GET）は通す。中身を読ませないのはブラウザの決まり（CORS）の役目
        self.assertEqual(self.client.get(f"/api/documents/{doc['id']}", headers=evil).status_code, 200)

    def convert_ok_with(self, headers: dict) -> dict:
        r = self.client.post("/api/convert", files={"file": ("doc.html", HTML)}, headers=headers)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_unknown_host_names_are_refused_in_the_installed_app(self):
        # 知らない名前の判定は、画面も配るとき（インストール版）だけ。起動のときに決まるので、別のプロセスで確かめる
        static = Path(_TMP.name) / "static"
        static.mkdir(exist_ok=True)
        (static / "index.html").write_text("<!DOCTYPE html><title>t</title>", encoding="utf-8")
        script = (
            "from fastapi.testclient import TestClient\n"
            "import api\n"
            "for host in ['localhost', '127.0.0.1', 'my-mac.local', 'evil.example', 'localhost.evil.example']:\n"
            "    c = TestClient(api.app, base_url=f'http://{host}:5180')\n"
            "    print(host, c.get('/api/health').status_code, c.get('/').status_code)\n"
        )
        env = {
            **os.environ,
            "YOMIOKOSHI_STATIC_DIR": str(static),
            "YOMIOKOSHI_ALLOWED_HOSTS": " my-mac.local ,",
        }
        out = subprocess.run(
            [sys.executable, "-W", "ignore", "-c", script],
            cwd=Path(__file__).resolve().parent.parent,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(
            out.stdout.split("\n")[:5],
            [
                "localhost 200 200",
                "127.0.0.1 200 200",
                "my-mac.local 200 200",  # YOMIOKOSHI_ALLOWED_HOSTS で足した名前
                "evil.example 400 400",
                "localhost.evil.example 400 400",
            ],
        )


# samples（リポジトリの直下）。コンテナでは /samples に読み取り専用でつなぐ：
#   docker run ... -v "$PWD/samples:/samples:ro" ...
SAMPLES = Path(os.environ.get("YOMIOKOSHI_SAMPLES", Path(__file__).resolve().parents[2] / "samples"))


def request_text(call: dict) -> str:
    """LLM に渡した中身のうち、文字の部分"""
    return "\n".join(part.get("text", "") for part in call["content"] if part.get("type") == "text")


def has_image(call: dict) -> bool:
    return any(part.get("type") == "image" for part in call["content"])


@unittest.skipUnless((SAMPLES / "screenreader.pdf").is_file(), f"サンプルが見つかりません：{SAMPLES}")
class SampleTest(unittest.TestCase):
    """samples の PDF・Word・Excel を本物の LibreOffice・OCR で通す（LLM は偽物なので、お金はかからない）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(api.app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.__exit__(None, None, None)

    def setUp(self) -> None:
        FAKE.reset()

    def convert(self, name: str) -> dict:
        r = self.client.post("/api/convert", files={"file": (name, (SAMPLES / name).read_bytes())})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["document"]

    def assert_pages(self, doc: dict, total: int, unit: str = "ページ"):
        """1 ページに 1 回ずつ頼み、本文に「Nページ目（全Mページ）」の行がすべてある"""
        self.assertEqual(len(FAKE.calls), total)
        self.assertEqual(doc["pages"], total)
        for n in range(1, total + 1):
            self.assertIn(f"\n{n}{unit}目（全{total}{unit}）\n", "\n" + doc["text"])
        self.assertEqual(doc["page_images"], list(range(1, total + 1)))
        self.assertTrue(all(has_image(c) for c in FAKE.calls))

    def test_pdf_two_columns_sends_image_ocr_and_embedded_text(self):
        doc = self.convert("screenreader.pdf")
        self.assert_pages(doc, 2)
        first, second = (request_text(c) for c in FAKE.calls)
        for text in (first, second):
            self.assertIn("OCR 結果", text)
            self.assertIn("埋め込みテキスト", text)
        self.assertIn("スクリーンリーダーとは", first)
        self.assertIn("PC-Talker", second)  # 2 ページ目の表
        # タグ付き PDF の図の代替テキストは、図のあるページ（1 ページ目）にだけ付ける
        self.assertIn("作成者が設定した代替テキスト", first)
        self.assertIn("4つの箱が矢印でつながっている", first)
        self.assertNotIn("作成者が設定した代替テキスト", second)

    def test_scanned_pdf_is_read_by_ocr(self):
        doc = self.convert("screenreader-scan.pdf")
        self.assert_pages(doc, 2)
        first = request_text(FAKE.calls[0])
        self.assertNotIn("埋め込みテキスト", first)  # 文字の情報がない
        self.assertIn("スクリーンリーダー", first)  # 画像から読み取れている

    def test_word_goes_through_pdf(self):
        doc = self.convert("universal-design.docx")
        self.assertGreaterEqual(doc["pages"], 2)
        self.assert_pages(doc, doc["pages"])
        text = "\n".join(request_text(c) for c in FAKE.calls)
        self.assertIn("ユニバーサルデザインとは", text)
        self.assertIn("バリアフリー", text)  # 表
        # Word の図の代替テキストが、図のあるページに付く
        with_alt = [request_text(c) for c in FAKE.calls if "作成者が設定した代替テキスト" in request_text(c)]
        self.assertEqual(len(with_alt), 1)
        self.assertIn("手すりつきの5段の階段", with_alt[0])

    def test_excel_sends_each_sheet_as_text(self):
        doc = self.convert("tenji-block.xlsx")
        self.assertEqual([c["name"] for c in FAKE.calls], ["シート 年表", "シート JIS規格", "シート 種類と課題"])
        self.assertFalse(any(has_image(c) for c in FAKE.calls))
        timeline, jis, kinds = (request_text(c) for c in FAKE.calls)
        self.assertIn("結合セル: A1:D1", timeline)
        self.assertIn("三宅精一", timeline)
        self.assertIn("B7: 12", jis)  # 点のてっぺんの直径（数値のセル）
        self.assertIn("内方表示ブロック", kinds)
        self.assertIn("歩きスマホ", kinds)  # 同じシートの 2 つ目の表
        for sheet in ("年表", "JIS規格", "種類と課題"):
            self.assertIn(f"シート「{sheet}」", doc["text"])

    def test_estimate_tells_embedded_text_from_scan(self):
        for name, source in (("screenreader.pdf", "embedded"), ("screenreader-scan.pdf", "ocr")):
            with self.subTest(name):
                r = self.client.post("/api/estimate", files={"file": (name, (SAMPLES / name).read_bytes())})
                self.assertEqual(r.status_code, 200, r.text)
                e = r.json()
                self.assertEqual((e["pages"], e["chars_source"]), (2, source))
                self.assertGreater(e["chars"], 500)
        self.assertEqual(FAKE.calls, [])


class RegistryTest(unittest.TestCase):
    def load(self, text: str):
        path = Path(_TMP.name) / "check.yaml"
        path.write_text(text, encoding="utf-8")
        return llm.registry.load(path)

    def test_mistakes_are_reported(self):
        base = "{id: a, provider: anthropic, label: A, usd_per_1m_tokens: {input: 1, output: 2}%s}"
        bad = {
            "モデルなし": "models: []",
            "知らない会社": "models:\n - {id: a, provider: x, label: A, usd_per_1m_tokens: {input: 1, output: 2}}",
            "マイナスの料金": "models:\n - {id: a, provider: anthropic, label: A, usd_per_1m_tokens: {input: -1, output: 2}}",
            "知らない項目": "models:\n - " + (base % "").replace("output: 2", "output: 2, cachex: 1"),
            "同じ id": "models:\n - " + base % "" + "\n - " + base % "",
            "全部止めた": "models:\n - " + base % ", enabled: false",
            "true/false でない": "models:\n - " + base % ', enabled: "no"',
        }
        for name, text in bad.items():
            with self.subTest(name):
                with self.assertRaises(llm.ModelsFileError):
                    self.load(text)

    def test_cache_prices_default_to_input(self):
        (m,) = self.load("models:\n - {id: a, provider: anthropic, label: A, usd_per_1m_tokens: {input: 3, output: 9}}")
        self.assertEqual((m.price.cache_read, m.price.cache_write), (3.0, 3.0))

    def test_unknown_model_is_priced_as_default(self):
        u = llm.Usage()
        u.add("responded-by-other-model", 1_000_000, 0)
        self.assertAlmostEqual(u.usd, 2.0)


if __name__ == "__main__":
    unittest.main()
