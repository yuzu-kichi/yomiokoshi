"""本物の LLM を呼ぶ通しのテスト。料金がかかる（短い HTML なので、1 回で数円）。

ふだんは飛ばす。動かすときだけ YOMIOKOSHI_LIVE_TEST=1 を付ける：
    docker compose exec -e YOMIOKOSHI_LIVE_TEST=1 backend python -m unittest tests.test_live -v

ゆっくり変換は、送って受け取るまで数分〜1 時間かかることがあるので、さらに
YOMIOKOSHI_LIVE_BATCH=1 を付けたときだけ待つ（付けないときは、送ってすぐ取り消す）。
データは一時フォルダに作るので、ふだんの変換結果には触らない。モデルは models.yaml の本物の一覧。
"""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

LIVE = os.environ.get("YOMIOKOSHI_LIVE_TEST") == "1"
WAIT_BATCH = os.environ.get("YOMIOKOSHI_LIVE_BATCH") == "1"

HTML = (
    "<html><head><title>お知らせ</title></head><body>"
    "<h1>図書館の休館日</h1><p>12月29日から1月3日まで休館します。</p>"
    "<table><tr><th>日</th><th>開館</th></tr><tr><td>12月28日</td><td>10時〜17時</td></tr></table>"
    "</body></html>"
).encode()


@unittest.skipUnless(LIVE, "本物の LLM を呼ぶテストは YOMIOKOSHI_LIVE_TEST=1 のときだけ動かす")
class LiveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="yomiokoshi-live-")
        os.environ["YOMIOKOSHI_DATA_DIR"] = str(Path(cls.tmp.name) / "data")
        os.environ["YOMIOKOSHI_PREP_DIR"] = str(Path(cls.tmp.name) / "prep")
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        if "store" in sys.modules:
            raise RuntimeError("test_live は単独で動かしてください（python -m unittest tests.test_live）")
        from fastapi.testclient import TestClient

        import api
        import jobs
        import llm

        api.POLL_SECONDS = 3600
        cls.api, cls.jobs, cls.llm = api, jobs, llm
        cls.client = TestClient(api.app)
        cls.client.__enter__()
        cls.spent_jpy = 0.0

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.__exit__(None, None, None)
        print(f"\nこのテストでかかった料金：約 {cls.spent_jpy:.2f} 円")
        cls.tmp.cleanup()

    def usable_models(self) -> list:
        ok = {k["provider"] for k in self.llm.key_statuses() if k["status"] == "ok"}
        return [m for m in self.llm.selectable_models() if m.provider in ok]

    def test_convert_and_chat_with_each_model(self):
        models = self.usable_models()
        self.assertTrue(models, "キーが有効なモデルがありません")
        for m in models:
            with self.subTest(model=m.id):
                r = self.client.post("/api/convert", files={"file": ("notice.html", HTML)}, data={"model": m.id})
                self.assertEqual(r.status_code, 200, r.text)
                body = r.json()
                type(self).spent_jpy += body["cost"]["jpy"]
                self.assertEqual(body["cost"]["model"], m.id)
                self.assertIn("休館", body["document"]["text"])
                self.assertGreater(body["cost"]["input_tokens"], 0)

                doc_id = body["document"]["id"]
                r = self.client.post(
                    f"/api/documents/{doc_id}/chat",
                    json={"instruction": "最後に「以上です。」という一文を足してください。", "model": m.id},
                )
                self.assertEqual(r.status_code, 200, r.text)
                chat = r.json()
                type(self).spent_jpy += chat["cost"]["jpy"]
                self.assertTrue(chat["changed"], chat)
                self.assertIn("以上です", chat["document"]["text"])

    def test_batch(self):
        model = self.usable_models()[0]
        r = self.client.post(
            "/api/jobs", files={"file": ("notice.html", HTML)}, data={"job_id": "live-1", "model": model.id}
        )
        self.assertEqual(r.status_code, 202, r.text)
        job = self.wait(lambda j: j["status"] != "preparing", 120)
        self.assertEqual(job["status"], "waiting", job)
        if not WAIT_BATCH:
            self.assertEqual(self.client.delete("/api/jobs/live-1").status_code, 204)
            return
        deadline = time.time() + 3600
        while time.time() < deadline:
            self.jobs.poll_jobs()
            job = self.client.get("/api/jobs/live-1").json()
            if job["status"] in ("done", "error"):
                break
            time.sleep(30)
        self.assertEqual(job["status"], "done", job)
        doc = self.client.get(f"/api/documents/{job['document_id']}").json()
        type(self).spent_jpy += doc["conversion_cost"]["jpy"]
        self.assertTrue(doc["conversion_cost"]["batch"])
        self.assertIn("休館", doc["text"])

    def wait(self, done, seconds: float) -> dict:
        deadline = time.time() + seconds
        while time.time() < deadline:
            job = self.client.get("/api/jobs/live-1").json()
            if done(job):
                return job
            time.sleep(0.5)
        self.fail("時間内に終わりませんでした")


if __name__ == "__main__":
    unittest.main()
