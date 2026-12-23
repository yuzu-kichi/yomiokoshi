"""API を一通り動かすテスト。LLM は偽物（fake_llm）なので、お金はかからない。

動かし方（backend のコンテナの中で）：
    docker compose exec backend python -m unittest discover -s tests -t . -v

samples の PDF・Word・Excel を使うテスト（SampleTest）は、samples が見えるときだけ動く。
compose のコンテナには samples をつないでいないので、使い捨てのコンテナでつないで動かす：
    docker run --rm -v "$PWD/backend:/app" -v "$PWD/samples:/samples:ro" -w /app \
        --entrypoint /opt/venv/bin/python yomiokoshi-backend -m unittest discover -s tests -t .

データは一時フォルダに作るので、ふだんの変換結果には触らない。
Word・PowerPoint の変換（LibreOffice）は本物を使う。文字の読み取り（NDLOCR-Lite）は、起動に 1 回 10 秒ほど
かかるので、samples を読むテスト（SampleTest）でだけ本物を使う。
"""

import io
import os
import subprocess
import sys
import tempfile
import threading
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
  # 偽の LLM（開発用）は、いちばん上にあっても既定のモデルにならない
  - id: fake-a
    provider: fake
    label: 偽の LLM
    usd_per_1m_tokens: {input: 2.0, output: 10.0}
    fake: {delay: 0}
  - id: fake-costly
    provider: fake
    label: 偽の LLM（高くつく）
    usd_per_1m_tokens: {input: 2.0, output: 10.0}
    fake: {delay: 0, costly_from: 1, costly_scale: 10}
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
  - id: model-light
    provider: anthropic
    label: 軽いモデル
    hidden: true
    light: true
    usd_per_1m_tokens: {input: 0.5, output: 1.0}
  # 音声ファイルを作るモデル（テストでは FAKE が答える）。選択肢には出ない
  - id: speech-a
    provider: gemini
    label: 声 A
    speech: true
    usd_per_1m_tokens: {input: 0.5, output: 9.0}
""",
    encoding="utf-8",
)
os.environ["YOMIOKOSHI_MODELS_FILE"] = str(MODELS_YAML)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
import jobs  # noqa: E402
import store  # noqa: E402
import llm  # noqa: E402
from tests.fake_llm import INPUT_TOKENS, OUTPUT_TOKENS, FakeProvider  # noqa: E402

FAKE = FakeProvider()
llm._PROVIDERS["anthropic"] = FAKE
llm._PROVIDERS["gemini"] = FAKE  # 音声のモデル（speech-a）
llm._KEY_CHECKERS = {"anthropic": FAKE, "openai": FAKE, "gemini": FAKE}
api.POLL_SECONDS = 3600  # ゆっくり変換の確認は、テストの中で直接呼ぶ
jobs.RETRY_WAITS = ()  # 失敗したページのやり直しは、それを確かめるテストでだけ待つ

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


def make_pptx(slides: int = 2) -> bytes:
    from pptx import Presentation

    prs = Presentation()
    for title in (f"{i + 1} 枚目の題" for i in range(slides)):
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = "本文の行"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def fake_ocr(images, workdir, progress=None, offset=0) -> dict[str, list[dict]]:
    """本物と同じ形の結果をすぐ返す。どの画像にも 1 行だけ書いてあることにする"""
    box = [[100, 100], [100, 140], [700, 100], [700, 140]]
    if progress:
        progress.set_done(offset + len(images))
    return {img.name: [{"id": 0, "boundingBox": box, "isVertical": "false", "text": "読み取った行"}] for img in images}


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        ocr = mock.patch("pipeline.run_ocr", side_effect=fake_ocr)
        ocr.start()
        cls.addClassCleanup(ocr.stop)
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

    def test_fake_models_are_offered_separately(self):
        c = self.client.get("/api/config").json()
        self.assertEqual([m["id"] for m in c["dev_models"]], ["fake-a", "fake-costly"])
        self.assertEqual(llm.default_model().id, "model-a")
        self.assertNotIn("fake-a", [k["provider"] for k in self.client.get("/api/keys").json()])

    def test_fake_model_converts_without_ocr_or_charge(self):
        with mock.patch("pipeline.run_ocr", side_effect=AssertionError("OCR を呼んだ")):
            body = self.convert_ok(name="page.png", data=make_png(), model="fake-a")
        self.assertIn("【fake-a】", body["document"]["text"])
        self.assertEqual(FAKE.calls, [])  # 本物の会社の代わり（テスト用）には頼んでいない
        self.assertGreater(body["cost"]["usd"], 0)  # 料金の表示は、頼みごとの大きさから出す
        costly = self.convert_ok(name="page.png", data=make_png(), model="fake-costly", allow_duplicate="true")
        self.assertAlmostEqual(costly["cost"]["usd"], body["cost"]["usd"] * 10, delta=body["cost"]["usd"] * 0.1)

    def test_fake_settings_are_checked(self):
        bad = Path(_TMP.name) / "bad-models.yaml"
        bad.write_text(
            "models:\n  - {id: m, provider: anthropic, label: M, usd_per_1m_tokens: {input: 1, output: 1}}\n"
            "  - {id: f, provider: fake, label: F, usd_per_1m_tokens: {input: 1, output: 1}, fake: {speed: 1}}\n",
            encoding="utf-8",
        )
        with self.assertRaises(llm.ModelsFileError):
            llm.registry.load(bad)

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

    def test_save_key_any_prefix(self):
        self._keep_env("GEMINI_API_KEY")
        # 知らない形のキーも、提供元に通れば保存する（頭の文字は表示しない）
        for prefix, shown in [("AQ.", "AQ."), ("AIza", "AIza"), ("new_", "")]:
            with self.subTest(prefix=prefix):
                key = prefix + "x" * 20 + "." + "y" * 20 + "AbCd"
                r = self.put_key("gemini", key)
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual({k["provider"]: k for k in r.json()}["gemini"]["hint"], f"{shown}…AbCd")
                self.assertIn(f"GEMINI_API_KEY={key}", self.ENV_FILE.read_text(encoding="utf-8").splitlines())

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
        self.assertEqual(set(e["by_model"]), {"model-a", "model-b", "model-nobatch", "fake-a", "fake-costly"})
        self.assertEqual(e["jpy_low"], e["by_model"]["model-a"]["jpy_low"])
        # モデル B は入力も出力も A の 2 倍の料金。原文の言語の判定（同じ会社の軽いモデル）は、どちらも同じ額
        import estimate

        detect = estimate.lang_detect_usd(llm.find("model-a")) * 1.5  # HTML の幅の上の倍率
        a, b = (e["by_model"][m]["usd_high"] - detect for m in ("model-a", "model-b"))
        self.assertAlmostEqual(b, a * 2, places=3)
        self.assertEqual(FAKE.calls, [])
        self.assertEqual(FAKE.lang_calls, [])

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
        self.assertIn("読み取った行", request_text(FAKE.calls[0]))  # OCR の結果も渡す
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

    # ---- 原文の言語

    def test_language_is_detected_with_the_light_model(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx())["document"]
        self.assertEqual([c["model"] for c in FAKE.lang_calls], ["model-light"])
        self.assertEqual((doc["source_lang"], doc["source_lang_detected"]), ("ja", True))
        self.assertEqual(doc["lang_cost"]["model"], "model-light")
        self.assertAlmostEqual(doc["total_usd"], usd(2.0, 10.0) * 2 + usd(0.5, 1.0))
        # 判定に渡すのは本文だけ（区切りの行は除く）
        self.assertNotIn("1枚目（全2枚）", FAKE.lang_calls[0]["content"][0]["text"])

    def test_english_documents_get_english_position_lines(self):
        FAKE.lang = "en"
        doc = self.convert_ok(name="slides.pptx", data=make_pptx())["document"]
        self.assertEqual(doc["source_lang"], "en")
        self.assertTrue(doc["text"].startswith("Slide 1 of 2\n\n"), doc["text"])
        # 英語の原文から日本語へ。区切りの行は日本語の形になる
        r = self.translate(doc["id"], lang="ja")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("2枚目（全2枚）", r.json()["document"]["translations"][0]["text"])
        # 英語の区切りの行のまま、ページごとに手で直せる
        r = self.edit_page(doc["id"], 2, "edited")
        self.assertIn("Slide 2 of 2\n\nedited", r.json()["text"])

    def test_failed_detection_still_saves_and_guesses(self):
        FAKE.lang_fail = llm.UnavailableError("混み合っています")
        doc = self.convert_ok()["document"]
        self.assertEqual((doc["source_lang"], doc["source_lang_detected"], doc["lang_cost"]), ("ja", False, None))

    def test_source_language_can_be_corrected(self):
        doc = self.convert_ok()["document"]
        r = self.client.put(f"/api/documents/{doc['id']}/source-lang", json={"lang": "ko"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["source_lang"], r.json()["source_lang_detected"]), ("ko", True))
        self.assertEqual(r.json()["text"], doc["text"])
        bad = self.client.put(f"/api/documents/{doc['id']}/source-lang", json={"lang": "xx"})
        self.assertEqual(bad.status_code, 422)

    # ---- 翻訳

    def translate(self, doc_id: int, **body):
        return self.client.post(f"/api/documents/{doc_id}/translate", json=body)

    # ---- 通常の変換の仕事（サーバーが裏で進める・取り消し・やり直し・続きから）

    def start(self, job_id: str, name="slides.pptx", data=None, **form) -> dict:
        r = self.client.post(
            "/api/convert/start", files={"file": (name, data or make_pptx())}, data={"job_id": job_id, **form}
        )
        self.assertEqual(r.status_code, 202, r.text)
        return r.json()

    def wait_job(self, job_id: str, until=("done", "error")) -> dict | None:
        """仕事が until のどれかになる（または消える）まで待つ。"""
        for _ in range(1200):
            r = self.client.get(f"/api/jobs/{job_id}")
            if r.status_code == 404:
                return None
            status = r.json()["status"]
            if status in until and (status not in ("done", "error") or job_id not in api.PROGRESS):
                return r.json()
            time.sleep(0.05)
        self.fail(f"{job_id} が終わりません")

    def test_conversion_runs_as_a_job(self):
        job = self.start("job-now")
        self.assertEqual(job["mode"], "now")
        done = self.wait_job("job-now")
        self.assertEqual(done["status"], "done")
        self.assertEqual((done["total"], done["done"]), (2, 2))
        doc = self.client.get(f"/api/documents/{done['document_id']}").json()
        self.assertIn("1枚目（全2枚）", doc["text"])
        self.assertEqual(doc["conversion_cost"]["requests"], 2)
        # 終わったものは一覧（待っているもの）には出ず、作業の場所も残らない
        self.assertNotIn("job-now", [j["id"] for j in self.client.get("/api/jobs").json()])
        self.assertFalse(store.job_dir("job-now").exists())

    def test_cancel_keeps_the_finished_pages(self):
        gate = threading.Event()
        real_call = FAKE.call

        def slow(*args, **kw):
            gate.wait(5)
            return real_call(*args, **kw)

        with mock.patch.object(FAKE, "call", side_effect=slow), mock.patch.object(jobs, "PARALLEL_REQUESTS", 1):
            self.start("job-cancel")
            self.wait_job("job-cancel", until=("running",))
            self.assertEqual(self.client.delete("/api/jobs/job-cancel").status_code, 204)
            self.assertEqual(self.client.get("/api/jobs/job-cancel").json()["status"], "canceling")
            gate.set()  # 頼んでいる途中の 1 枚目は終わるのを待つ。2 枚目は頼まない
            done = self.wait_job("job-cancel")
        doc = self.client.get(f"/api/documents/{done['document_id']}").json()
        self.assertIn("page_0001.png を読み上げ用にしました", doc["text"])
        self.assertIn(jobs.NOT_CONVERTED, doc["text"])
        self.assertEqual(doc["conversion_cost"]["requests"], 1)

    def test_cancel_before_any_page_leaves_nothing(self):
        gate = threading.Event()
        real_plan = jobs.make_plan
        with mock.patch.object(jobs, "make_plan", side_effect=lambda *a: gate.wait(5) and real_plan(*a)):
            self.start("job-cancel-early")
            self.client.delete("/api/jobs/job-cancel-early")
            gate.set()
            self.assertIsNone(self.wait_job("job-cancel-early"))
        self.assertEqual(FAKE.calls, [])

    def test_cancel_before_the_job_starts_is_kept(self):
        # 仕事のスレッドが動き出す前に取り消しが届いても、上書きしない（無視して変換すると料金がかかる）
        gate = threading.Event()
        real_run = jobs.run_now_job
        with mock.patch.object(jobs, "run_now_job", side_effect=lambda *a: gate.wait(5) and real_run(*a)):
            self.start("job-cancel-first")
            self.client.delete("/api/jobs/job-cancel-first")
            gate.set()
            self.assertIsNone(self.wait_job("job-cancel-first"))
        self.assertEqual(FAKE.calls, [])

    def test_passing_failures_are_retried(self):
        FAKE.fail = llm.UnavailableError("混み合っています")
        with mock.patch.object(jobs, "RETRY_WAITS", (0, 0)):
            body = self.convert_ok(name="page.png", data=make_png())
        self.assertNotIn(jobs.NOT_CONVERTED, body["document"]["text"])
        self.assertEqual(len(FAKE.calls), 1)  # 失敗した 1 回は数えない

    def test_failed_job_resumes_from_the_saved_pages(self):
        real_call = FAKE.call

        def fail_second(model, system, content, name, usage, output_format):
            if name == "page_0002.png":
                raise llm.KeyRejectedError("キーが通りません")
            return real_call(model, system, content, name, usage, output_format)

        with mock.patch.object(FAKE, "call", side_effect=fail_second), mock.patch.object(jobs, "PARALLEL_REQUESTS", 1):
            self.start("job-resume")
            failed = self.wait_job("job-resume")
        self.assertEqual(failed["status"], "error")
        self.assertEqual(failed["error"], "キーが通りません")
        self.assertEqual(failed["done"], 1)
        self.assertIn("job-resume", [j["id"] for j in self.client.get("/api/jobs").json()])
        # 続きから進めると（サーバーの再起動と同じ）、終わっていない 2 枚目だけを頼む
        FAKE.reset()
        api.launch_now_job("job-resume")
        done = self.wait_job("job-resume")
        self.assertEqual(done["status"], "done")
        self.assertEqual([c["name"] for c in FAKE.calls], ["page_0002.png"])
        doc = self.client.get(f"/api/documents/{done['document_id']}").json()
        self.assertEqual(doc["conversion_cost"]["requests"], 2)

    # ---- 承知した額での一時停止・続ける・ここまでで終える・残りのページの変換

    def test_pauses_at_the_approved_amount_and_continues(self):
        # 承知した額は 1 枚分の半分。1 枚目は頼み（まだ 0 円）、使った額が達したので 2 枚目は頼まずに止まる
        half = usd(2.0, 10.0) * 0.5 * llm.USD_JPY
        with mock.patch.object(jobs, "PARALLEL_REQUESTS", 1):
            self.start("job-pause", limit_jpy=str(half))
            paused = self.wait_job("job-pause", until=("paused", "done", "error"))
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(paused["done"], 1)
        self.assertEqual(len(FAKE.calls), 1)
        self.assertAlmostEqual(paused["limit_jpy"], round(half, 1))
        self.assertGreater(paused["remaining_jpy"], 0)
        self.assertIn("job-pause", [j["id"] for j in self.client.get("/api/jobs").json()])

    def test_stops_before_going_over_the_approved_amount(self):
        # 承知した額は 6.5 枚分。同時に 4 枚頼んでいても、頼んでいる途中の分を見込んで、超える前に止める
        one = usd(2.0, 10.0)
        self.start("job-ahead", data=make_pptx(10), limit_jpy=str(one * 6.5 * llm.USD_JPY))
        paused = self.wait_job("job-ahead", until=("paused", "done", "error"))
        self.assertEqual(paused["status"], "paused")
        self.assertLessEqual(paused["spent"]["usd"], one * 6.5)
        self.assertGreaterEqual(paused["done"], 4)

    def test_continue_after_pause_converts_the_rest(self):
        one = usd(2.0, 10.0)
        with mock.patch.object(jobs, "PARALLEL_REQUESTS", 1):
            self.start("job-go", name="page.png", data=make_png(), limit_jpy="0")
            paused = self.wait_job("job-go", until=("paused", "done", "error"))
            self.assertEqual((paused["status"], paused["done"]), ("paused", 0))
            r = self.client.post("/api/jobs/job-go/resume", json={"extra_jpy": one * 2 * llm.USD_JPY})
            self.assertEqual(r.status_code, 200, r.text)
            done = self.wait_job("job-go")
        self.assertEqual(done["status"], "done")
        doc = self.client.get(f"/api/documents/{done['document_id']}").json()
        self.assertNotIn(jobs.NOT_CONVERTED, doc["text"])
        self.assertEqual(doc["rests"], [])

    def test_finish_here_then_convert_the_rest_as_a_new_version(self):
        with mock.patch.object(jobs, "PARALLEL_REQUESTS", 1):
            # 承知した額をとても小さくして、1 枚目のあとで止める
            self.start("job-rest", limit_jpy="0.000001")
            self.wait_job("job-rest", until=("paused",))
            r = self.client.post("/api/jobs/job-rest/finish")
            self.assertEqual(r.status_code, 200, r.text)
            doc = self.client.get(f"/api/documents/{r.json()['document_id']}").json()
            self.assertEqual(doc["text"].count(jobs.NOT_CONVERTED), 1)
            self.assertEqual(doc["rests"][0]["remaining"], 1)
            self.assertEqual(doc["rests"][0]["status"], "done")
            self.assertGreater(doc["rests"][0]["remaining_jpy"], 0)
            # 一覧（進行中）には出ない
            self.assertNotIn("job-rest", [j["id"] for j in self.client.get("/api/jobs").json()])
            FAKE.reset()
            self.assertEqual(self.client.post("/api/jobs/job-rest/resume", json={"extra_jpy": None}).status_code, 200)
            self.wait_job("job-rest", until=("done",))
        self.assertEqual([c["name"] for c in FAKE.calls], ["page_0002.png"])
        doc = self.client.get(f"/api/documents/{doc['id']}").json()
        self.assertNotIn(jobs.NOT_CONVERTED, doc["text"])
        self.assertIn("page_0002.png を読み上げ用にしました", doc["text"])
        self.assertEqual(doc["current_version"], 2)
        rest = [v for v in doc["versions"] if v["origin"] == "rest"]
        self.assertEqual(len(rest), 1)
        self.assertEqual(rest[0]["parent_number"], 1)
        self.assertEqual([c["kind"] for c in doc["extra_costs"]], ["convert_rest"])
        self.assertEqual(doc["rests"], [])
        self.assertFalse(store.job_dir("job-rest").exists())

    def test_jobs_that_cannot_continue_are_refused(self):
        body = self.convert_ok(name="page.png", data=make_png(), job_id="job-whole")
        self.assertEqual(body["document"]["rests"], [])
        self.assertEqual(self.client.post("/api/jobs/job-whole/resume", json={}).status_code, 409)
        self.assertEqual(self.client.post("/api/jobs/job-whole/finish").status_code, 409)
        self.assertEqual(self.client.post("/api/jobs/nothing/resume", json={}).status_code, 404)

    def test_deleting_a_partial_document_removes_its_job(self):
        with mock.patch.object(jobs, "PARALLEL_REQUESTS", 1):
            self.start("job-gone", limit_jpy="0.000001")
            self.wait_job("job-gone", until=("paused",))
            doc_id = self.client.post("/api/jobs/job-gone/finish").json()["document_id"]
        self.client.delete(f"/api/documents/{doc_id}")
        self.assertIsNone(store.get_job("job-gone"))
        self.assertFalse(store.job_dir("job-gone").exists())

    # ---- 翻訳の仕事

    def start_translation(self, doc_id: int, job_id: str, **body) -> dict:
        r = self.client.post(f"/api/documents/{doc_id}/translate/start", json={"lang": "en", "job_id": job_id, **body})
        self.assertEqual(r.status_code, 202, r.text)
        return r.json()

    def test_translation_runs_as_a_job(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx(3))["document"]
        FAKE.reset()
        job = self.start_translation(doc["id"], "tr-1")
        self.assertEqual((job["translate_lang"], job["document_id"]), ("en", doc["id"]))
        done = self.wait_job("tr-1")
        self.assertEqual(done["status"], "done")
        self.assertEqual(len(FAKE.calls), 3)
        doc = self.client.get(f"/api/documents/{doc['id']}").json()
        en = next(t for t in doc["translations"] if t["lang"] == "en")
        self.assertIn("Slide 2 of 3", en["text"])
        self.assertNotIn(jobs.NOT_TRANSLATED, en["text"])
        self.assertEqual(doc["rests"], [])
        self.assertGreater(doc["translation_usd"], 0)
        self.assertFalse(store.job_dir("tr-1").exists())

    def test_translation_pauses_and_translates_the_rest_later(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx(3))["document"]
        with mock.patch.object(jobs, "PARALLEL_REQUESTS", 1):
            self.start_translation(doc["id"], "tr-rest", limit_jpy=0.000001)
            paused = self.wait_job("tr-rest", until=("paused", "done", "error"))
            self.assertEqual((paused["status"], paused["done"]), ("paused", 1))
            r = self.client.post("/api/jobs/tr-rest/finish")
            self.assertEqual(r.status_code, 200, r.text)
            doc = self.client.get(f"/api/documents/{doc['id']}").json()
            en = next(t for t in doc["translations"] if t["lang"] == "en")
            self.assertEqual(en["text"].count(jobs.NOT_TRANSLATED), 2)
            self.assertEqual([(x["lang"], x["remaining"]) for x in doc["rests"]], [("en", 2)])
            first_usd = doc["translation_usd"]
            FAKE.reset()
            self.assertEqual(self.client.post("/api/jobs/tr-rest/resume", json={"extra_jpy": None}).status_code, 200)
            self.wait_job("tr-rest", until=("done",))
        self.assertEqual(len(FAKE.calls), 2)
        doc = self.client.get(f"/api/documents/{doc['id']}").json()
        en = next(t for t in doc["translations"] if t["lang"] == "en")
        self.assertNotIn(jobs.NOT_TRANSLATED, en["text"])
        self.assertEqual(en["current_version"], 2)
        rest = [v for v in doc["versions"] if v["lang"] == "en" and v["origin"] == "rest"]
        self.assertEqual(len(rest), 1)
        self.assertGreater(rest[0]["cost"]["usd"], 0)
        self.assertGreater(doc["translation_usd"], first_usd)
        self.assertEqual(doc["rests"], [])
        # 原文には触れない
        self.assertEqual(doc["current_version"], 1)

    def test_canceling_a_translation_keeps_the_finished_parts(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx(3))["document"]
        gate = threading.Event()
        original = FAKE.call

        def slow(*args, **kwargs):
            gate.wait(5)
            return original(*args, **kwargs)

        with mock.patch.object(jobs, "PARALLEL_REQUESTS", 1), mock.patch.object(FAKE, "call", slow):
            self.start_translation(doc["id"], "tr-cancel")
            self.wait_job("tr-cancel", until=("running",))
            self.client.delete("/api/jobs/tr-cancel")
            gate.set()
            self.wait_job("tr-cancel", until=("done",))
        doc = self.client.get(f"/api/documents/{doc['id']}").json()
        en = next(t for t in doc["translations"] if t["lang"] == "en")
        self.assertEqual(en["text"].count(jobs.NOT_TRANSLATED), 2)

    # ---- 音声ファイル

    def start_speech(self, doc: dict, job_id: str, **body) -> dict:
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test"}):
            r = self.client.post(
                f"/api/documents/{doc['id']}/speech/start",
                json={"version_id": doc["current_version_id"], "job_id": job_id, **body},
            )
        self.assertEqual(r.status_code, 202, r.text)
        return r.json()

    def test_speech_model_is_offered_separately(self):
        c = self.client.get("/api/config").json()
        self.assertEqual(c["speech_model"]["id"], "speech-a")
        self.assertNotIn("speech-a", [m["id"] for m in c["models"]])

    def test_speech_estimate_gives_the_length_and_cost(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx(3))["document"]
        r = self.client.post(f"/api/documents/{doc['id']}/speech/estimate", json={"version_id": doc["current_version_id"]})
        self.assertEqual(r.status_code, 200, r.text)
        e = r.json()
        self.assertEqual((e["model"], e["requests"]), ("speech-a", 3))
        self.assertGreater(e["seconds"], 0)
        self.assertLess(e["jpy_low"], e["jpy_high"])

    def test_speech_makes_one_mp3_for_the_version(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx(3))["document"]
        job = self.start_speech(doc, "sp-1")
        self.assertEqual((job["kind"], job["document_id"]), ("speech", doc["id"]))
        self.assertEqual(self.wait_job("sp-1")["status"], "done")
        # 区切りの行も一緒に読ませる
        self.assertEqual(len(FAKE.speech_calls), 3)
        first = min(FAKE.speech_calls, key=lambda c: c["name"])  # 同時に頼むので、来た順はばらばら
        self.assertTrue(first["text"].startswith("1枚目（全3枚）"), first["text"])
        doc = self.client.get(f"/api/documents/{doc['id']}").json()
        [audio] = doc["audio"]
        self.assertEqual((audio["version_id"], audio["missing"], audio["job_id"]), (doc["current_version_id"], 0, None))
        self.assertGreater(audio["seconds"], 0)
        [cost] = [c for c in doc["extra_costs"] if c["kind"] == "speech"]
        self.assertEqual(cost["note"], "原文の第1版の音声")
        self.assertEqual(cost["cost"]["requests"], 3)
        # 変換履歴に「音声あり」の印
        [item] = [d for d in self.client.get("/api/documents").json() if d["id"] == doc["id"]]
        self.assertTrue(item["has_audio"])
        r = self.client.get(f"/api/documents/{doc['id']}/audio/{audio['version_id']}")
        self.assertEqual((r.status_code, r.headers["content-type"]), (200, "audio/mpeg"))
        self.assertEqual(r.content[0], 0xFF)  # MP3 のフレームの頭
        self.assertEqual(len(r.content), audio["bytes"])
        self.assertFalse(store.job_dir("sp-1").exists())
        # 文書を消すと音声も消える
        self.client.delete(f"/api/documents/{doc['id']}")
        self.assertFalse(store.audio_path(doc["id"], audio["version_id"]).exists())

    def test_speech_pauses_and_makes_the_rest_later(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx(3))["document"]
        with mock.patch.object(jobs, "PARALLEL_REQUESTS", 1):
            self.start_speech(doc, "sp-rest", limit_jpy=0.000001)
            paused = self.wait_job("sp-rest", until=("paused", "done", "error"))
            self.assertEqual((paused["status"], paused["done"]), ("paused", 1))
            self.assertEqual(self.client.post("/api/jobs/sp-rest/finish").status_code, 200)
            d = self.client.get(f"/api/documents/{doc['id']}").json()
            [audio] = d["audio"]
            self.assertEqual((audio["missing"], audio["job_id"], audio["status"]), (2, "sp-rest", "done"))
            first = audio["bytes"]
            # 途中まで作った版は、作り始めずに「残りを音声にする」へ
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test"}):
                r = self.client.post(
                    f"/api/documents/{doc['id']}/speech/start",
                    json={"version_id": doc["current_version_id"], "job_id": "sp-again"},
                )
            self.assertEqual(r.status_code, 409, r.text)
            FAKE.reset()
            self.assertEqual(self.client.post("/api/jobs/sp-rest/resume", json={"extra_jpy": None}).status_code, 200)
            self.wait_job("sp-rest", until=("done",))
        self.assertEqual(len(FAKE.speech_calls), 2)
        d = self.client.get(f"/api/documents/{doc['id']}").json()
        [audio] = d["audio"]
        self.assertEqual((audio["missing"], audio["job_id"]), (0, None))
        self.assertGreater(audio["bytes"], first)
        costs = [c for c in d["extra_costs"] if c["kind"] == "speech"]
        self.assertEqual([c["cost"]["requests"] for c in costs], [1, 2])
        self.assertFalse(store.job_dir("sp-rest").exists())

    def test_speech_needs_the_key(self):
        doc = self.convert_ok()["document"]
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            r = self.client.post(
                f"/api/documents/{doc['id']}/speech/start",
                json={"version_id": doc["current_version_id"], "job_id": "sp-nokey"},
            )
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn("Google", r.json()["detail"])
        self.assertIsNone(store.get_job("sp-nokey"))

    def test_speech_refuses_models_that_cannot_speak(self):
        doc = self.convert_ok()["document"]
        r = self.client.post(
            f"/api/documents/{doc['id']}/speech/estimate", json={"version_id": doc["current_version_id"], "model": "model-a"}
        )
        self.assertEqual(r.status_code, 400, r.text)

    def test_unfinished_jobs_are_resumed_at_startup(self):
        store.create_job("job-left", "left.png", ".png", "model-a", mode="now")
        store.update_job("job-left", status="running")
        self.assertIn("job-left", jobs.recover_jobs())
        store.delete_job("job-left")

    # ---- 料金の見積もり・上限・二重実行

    def test_llm_calls_stop_at_the_usage_limit(self):
        # 承知した料金の上限（Usage.limit_usd）に達したら、次の呼び出しはしない（一時停止の仕組みで使う）
        usage = llm.Usage(model="model-a")
        usage.limit_usd = 1e-9
        llm.call("s", [{"type": "text", "text": "a"}], "1", usage)
        with self.assertRaises(llm.BudgetError):
            llm.call("s", [{"type": "text", "text": "b"}], "2", usage)
        self.assertEqual(len(FAKE.calls), 1)

    def test_chat_estimate_covers_the_longest_reply(self):
        doc = self.convert_ok()["document"]
        e = self.client.post(f"/api/documents/{doc['id']}/chat/estimate", json={"model": "model-b"}).json()
        self.assertEqual(e["model"], "model-b")
        self.assertLess(e["jpy_low"], e["jpy_high"])
        price = llm.find("model-b").price
        longest = llm.max_output_tokens(llm.find("model-b").provider) * price.output / 1_000_000
        self.assertGreater(e["usd_high"], longest)
        # 見積もりのあとも、チャットはふつうに使える
        r = self.client.post(f"/api/documents/{doc['id']}/chat", json={"instruction": "直して", "model": "model-b"})
        self.assertEqual(r.status_code, 200, r.text)

    def test_the_same_translation_runs_only_once_at_a_time(self):
        doc = self.convert_ok()["document"]
        # 英語の翻訳を進めている途中（止まっている）の仕事がある
        spec = {"doc_id": doc["id"], "version_id": doc["current_version_id"], "lang": "en"}
        store.create_job("tr-busy", "doc.html（英語）", "", "model-a", mode="now", options={"translate": spec})
        store.update_job("tr-busy", status="paused")
        r = self.translate(doc["id"], lang="en")
        self.assertEqual(r.status_code, 423, r.text)
        # ほかの言語は作れる
        self.assertEqual(self.translate(doc["id"], lang="zh-Hans").status_code, 200)

    def test_the_same_file_asks_before_converting_twice(self):
        import hashlib

        api.CONVERTING[hashlib.sha256(HTML).hexdigest()] = "doc.html"
        try:
            r = self.convert()
            self.assertEqual(r.status_code, 423, r.text)
            self.assertIn("doc.html", r.json()["detail"])
            self.convert_ok(allow_duplicate="true")
        finally:
            api.CONVERTING.clear()

    # ---- 名前で指定する言語

    THAI = {"status": "known", "code": "th", "label": "タイ語", "page": "หน้า {n} จาก {total}",
            "slide": "สไลด์ {n} จาก {total}", "figure": "ภาพ"}

    def name_language(self, doc_id: int, name: str, **body):
        return self.client.post(f"/api/documents/{doc_id}/languages", json={"name": name, **body})

    def test_named_language_is_checked_once_and_can_be_translated(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx())["document"]
        FAKE.names = {"タイ語": self.THAI}
        r = self.name_language(doc["id"], "タイ語")
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual((body["status"], body["code"], body["language"]["label"]), ("known", "th", "タイ語"))
        # 確かめるのは軽いモデル。料金は文書に記録する
        self.assertEqual(FAKE.name_calls[0]["model"], "model-light")
        self.assertEqual(body["cost"]["model"], "model-light")
        self.assertEqual([c["note"] for c in body["document"]["extra_costs"]], ["タイ語"])
        self.assertAlmostEqual(body["document"]["total_usd"], doc["total_usd"] + body["cost"]["usd"], places=6)
        # 同じ名前（前後の空白・全角半角の違いも）は、二度は確かめない
        again = self.name_language(doc["id"], " タイ語 ").json()
        self.assertEqual((again["code"], again["cost"], len(FAKE.name_calls)), ("th", None, 1))
        # その言語で翻訳できる。区切りの行はその言語の形
        r = self.translate(doc["id"], lang="th")
        self.assertEqual(r.status_code, 200, r.text)
        after = r.json()["document"]
        [th] = after["translations"]
        self.assertTrue(th["text"].startswith("สไลด์ 1 จาก 2\n\n"), th["text"])
        self.assertEqual([l["code"] for l in after["languages"]], ["th"])
        # 翻訳の指示に入るのは、確かめた名前
        self.assertIn("タイ語（言語タグ th）", FAKE.calls[-1]["system"])
        # その言語の版も、ページごとに手で直せる
        r = self.client.put(
            f"/api/documents/{doc['id']}/pages/2/text", json={"text": "แก้ไข", "version_id": th["current_version_id"]}
        )
        self.assertEqual(r.status_code, 200, r.text)
        [th2] = r.json()["translations"]
        self.assertIn("สไลด์ 2 จาก 2\n\nแก้ไข", th2["text"])

    def test_unknown_language_names_are_refused_and_remembered(self):
        doc = self.convert_ok()["document"]
        r = self.name_language(doc["id"], "あぼろげ語")
        self.assertEqual((r.status_code, r.json()["status"], r.json()["code"]), (200, "unknown", None))
        self.assertEqual(self.name_language(doc["id"], "あぼろげ語").json()["cost"], None)
        self.assertEqual(len(FAKE.name_calls), 1)
        # 登録していない言語では翻訳できない
        self.assertEqual(self.translate(doc["id"], lang="xx").status_code, 400)
        # 長すぎる名前は確かめない
        self.assertEqual(self.name_language(doc["id"], "あ" * 31).status_code, 422)

    def test_odd_language_forms_are_treated_as_unknown(self):
        doc = self.convert_ok()["document"]
        FAKE.names = {
            "数字だけ": {**self.THAI, "code": "xa", "page": "{n}/{total}"},
            "番号なし": {**self.THAI, "code": "xb", "slide": "สไลด์"},
            "タグがおかしい": {**self.THAI, "code": "Thai language"},
            "英語の形を写した": {**self.THAI, "code": "xc", "page": "Page {n} of {total}"},
        }
        for name in FAKE.names:
            self.assertEqual(self.name_language(doc["id"], name).json()["status"], "unknown", name)

    def test_ambiguous_names_return_candidates_and_builtin_names_map_to_builtins(self):
        doc = self.convert_ok()["document"]
        FAKE.names = {
            "ノルウェー語": {"status": "ambiguous", "candidates": ["ノルウェー語（ブークモール）", "ノルウェー語（ニーノシュク）"]},
            "english": {"status": "known", "code": "en", "label": "英語", "page": "Page {n} of {total}",
                        "slide": "Slide {n} of {total}", "figure": "Figure"},
        }
        r = self.name_language(doc["id"], "ノルウェー語").json()
        self.assertEqual((r["status"], len(r["candidates"])), ("ambiguous", 2))
        r = self.name_language(doc["id"], "English").json()
        self.assertEqual((r["status"], r["code"], r["language"]), ("known", "en", None))

    def test_translate_makes_a_version_per_language_and_keeps_the_source(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx())["document"]
        FAKE.reset()
        r = self.translate(doc["id"], lang="en", model="model-b")
        self.assertEqual(r.status_code, 200, r.text)
        after = r.json()["document"]
        # 原文は変わらない
        self.assertEqual((after["text"], after["current_version_id"]), (doc["text"], doc["current_version_id"]))
        [en] = after["translations"]
        self.assertEqual((en["lang"], en["current_version"]), ("en", 1))
        # 変換履歴に、翻訳のある言語の名前
        [item] = [d for d in self.client.get("/api/documents").json() if d["id"] == doc["id"]]
        self.assertEqual((item["translation_names"], item["has_audio"]), (["英語"], False))
        # 区切りの行は英語の形で、プログラムが作る。中身はスライドごとに 1 回ずつ頼む
        self.assertTrue(en["text"].startswith("Slide 1 of 2\n\n"), en["text"])
        self.assertIn("\n\n\nSlide 2 of 2\n\n", en["text"])
        self.assertEqual(len(FAKE.calls), 2)
        self.assertTrue(all(c["model"] == "model-b" for c in FAKE.calls))
        self.assertIn("英語に翻訳", FAKE.calls[0]["system"])
        self.assertNotIn("1枚目（全2枚）", FAKE.calls[0]["content"][0]["text"])
        # 料金は翻訳の版に記録し、文書の合計にも入る
        version = next(v for v in after["versions"] if v["lang"] == "en")
        self.assertEqual((version["origin"], version["parent_number"]), ("translate", 1))
        self.assertEqual(r.json()["cost"]["requests"], 2)
        self.assertGreater(after["translation_jpy"], 0)

    def test_easy_japanese_uses_the_rewriting_prompt(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx())["document"]
        FAKE.reset()
        r = self.translate(doc["id"], lang="ja-easy")
        self.assertEqual(r.status_code, 200, r.text)
        system = FAKE.calls[0]["system"]
        self.assertIn("やさしい日本語", system)
        self.assertIn("漢語", system)
        self.assertIn("1枚目（全部で2枚）", r.json()["document"]["translations"][0]["text"])

    def test_translate_only_from_a_source_version(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx())["document"]
        en = self.translate(doc["id"], lang="zh-Hans").json()["document"]["translations"][0]
        self.assertIn("第1张幻灯片（共2张）", en["text"])
        r = self.translate(doc["id"], lang="en", version_id=en["current_version_id"])
        self.assertEqual(r.status_code, 400)
        # 名前で指定していない言語は 400
        self.assertEqual(self.translate(doc["id"], lang="fr").status_code, 400)
        self.assertEqual(self.translate(999999, lang="en").status_code, 404)

    def test_translate_estimate_calls_no_llm(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx())["document"]
        FAKE.reset()
        r = self.client.post(f"/api/documents/{doc['id']}/translate/estimate", json={"lang": "en"})
        self.assertEqual(r.status_code, 200, r.text)
        est = r.json()
        self.assertEqual(est["requests"], 2)
        self.assertLessEqual(est["jpy_low"], est["jpy_high"])
        self.assertIn("model-b", est["by_model"])
        self.assertEqual(FAKE.calls, [])

    def test_chat_and_page_edit_on_a_translation(self):
        doc = self.convert_ok(name="slides.pptx", data=make_pptx())["document"]
        en1 = self.translate(doc["id"], lang="en").json()["document"]["translations"][0]
        # 手で直す：区切りの行（英語）はそのまま、そのページの中身だけ
        r = self.edit_page(doc["id"], 2, "edited slide two", version_id=en1["current_version_id"])
        self.assertEqual(r.status_code, 200, r.text)
        en2 = r.json()["translations"][0]
        self.assertEqual(en2["current_version"], 2)
        self.assertIn("Slide 2 of 2\n\nedited slide two", en2["text"])
        self.assertEqual(r.json()["text"], doc["text"])  # 原文は変わらない
        # チャットで直すと、英語の第 3 版になる
        FAKE.chat_edits = [{"old": "edited slide two", "new": "slide two, shorter"}]
        r = self.client.post(
            f"/api/documents/{doc['id']}/chat", json={"instruction": "shorter", "version_id": en2["current_version_id"]}
        )
        self.assertEqual(r.status_code, 200, r.text)
        en3 = r.json()["document"]["translations"][0]
        self.assertEqual(en3["current_version"], 3)
        self.assertIn("slide two, shorter", en3["text"])

    def test_translate_errors_become_status_codes(self):
        doc = self.convert_ok()["document"]
        FAKE.fail = llm.CreditError("残高が足りません")
        self.assertEqual(self.translate(doc["id"], lang="en").status_code, 402)
        self.assertEqual(self.client.get(f"/api/documents/{doc['id']}").json()["translations"], [])

    def test_translate_from_other_sites_is_refused(self):
        doc = self.convert_ok()["document"]
        r = self.client.post(
            f"/api/documents/{doc['id']}/translate", json={"lang": "en"}, headers={"Origin": "https://evil.example"}
        )
        self.assertEqual(r.status_code, 403)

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
        # 変換と、原文の言語の判定（軽いモデル）
        self.assertAlmostEqual(item["total_usd"], usd(2.0, 10.0) + usd(0.5, 1.0))
        self.assertNotIn("text", item)  # 一覧に本文は入れない
        # 翻訳も音声ファイルもまだない
        self.assertEqual((item["translation_names"], item["has_audio"]), ([], False))

    def test_progress_while_converting(self):
        self.assertEqual(self.client.get("/api/progress/nothing").status_code, 404)
        seen = []
        real_call = FAKE.call

        def call_and_look(*args, **kw):
            # LLM を呼んでいる最中に、画面と同じく進み具合を問い合わせる
            seen.append(self.client.get("/api/progress/job-progress").json())
            return real_call(*args, **kw)

        with mock.patch.object(FAKE, "call", side_effect=call_and_look):
            self.convert_ok(name="page.png", data=make_png(), job_id="job-progress")
        self.assertEqual(len(seen), 2)  # 変換と、原文の言語の判定
        snap = seen[0]
        self.assertGreaterEqual(snap["current"], 0)
        self.assertLess(snap["current"], len(snap["stages"]))
        self.assertTrue(all(isinstance(s, str) and s for s in snap["stages"]))
        # 終わったら消える
        self.assertEqual(self.client.get("/api/progress/job-progress").status_code, 404)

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
        # ページは同時に頼むので、頼んだ順ではなくページの順に並べて見る
        first, second = (request_text(c) for c in sorted(FAKE.calls, key=lambda c: c["name"]))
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
        first = request_text(min(FAKE.calls, key=lambda c: c["name"]))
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
        # シートは同時に頼むので、頼んだ順は決まらない
        calls = {c["name"]: c for c in FAKE.calls}
        self.assertEqual(sorted(calls), sorted(["シート 年表", "シート JIS規格", "シート 種類と課題"]))
        self.assertFalse(any(has_image(c) for c in FAKE.calls))
        timeline, jis, kinds = (request_text(calls[f"シート {n}"]) for n in ("年表", "JIS規格", "種類と課題"))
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
