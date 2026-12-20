"""OpenAI の呼び出し（llm/openai_api.py）のテスト。本物の API は呼ばない（httpx を偽物にする）。

    python -m unittest tests.test_openai -v
"""

import json
import os
import unittest
from unittest import mock

import httpx

from llm import openai_api
from llm.types import (
    CreditError,
    KeyRejectedError,
    LLMError,
    MissingKeyError,
    RateLimitError,
    Request,
    UnavailableError,
    Usage,
)

MODEL = "gpt-test"
IMAGE = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}


def response(status: int, body: dict | None = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("POST", "https://example.invalid/")
    if text is not None:
        return httpx.Response(status, text=text, request=request)
    return httpx.Response(status, json=body or {}, request=request)


def ok_body(text: str = "本文", **usage) -> dict:
    return {
        "status": "completed",
        "output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "content": [{"type": "output_text", "text": text}]},
        ],
        "usage": {"input_tokens": 1000, "output_tokens": 300, **usage},
    }


class OpenAITest(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"})
        env.start()
        self.addCleanup(env.stop)
        # 料金は登録の有無に依らず計算できるよう、ここでは入力・出力 1 ドル、キャッシュ読込 0.5、書込 2 ドル / 100 万トークン
        price = mock.patch(
            "llm.types.registry.price", return_value=mock.Mock(input=1.0, output=1.0, cache_read=0.5, cache_write=2.0)
        )
        price.start()
        self.addCleanup(price.stop)

    def send(self, reply: httpx.Response, content=None, output_format=None, system="指示"):
        with mock.patch("httpx.request", return_value=reply) as req:
            usage = Usage(model=MODEL)
            text = openai_api.call(MODEL, system, content or [{"type": "text", "text": "文"}], "p1", usage, output_format)
        return text, usage, req

    # ---- 1 回ずつ呼ぶ

    def test_request_shape(self):
        content = [{"type": "text", "text": "読んで", "cache_control": {"type": "ephemeral"}}, IMAGE]
        _, _, req = self.send(response(200, ok_body()), content=content)
        method, url = req.call_args.args
        kw = req.call_args.kwargs
        self.assertEqual(method, "POST")
        self.assertEqual(url, "https://api.openai.com/v1/responses")
        self.assertEqual(kw["headers"], {"Authorization": "Bearer test-key"})
        body = kw["json"]
        self.assertEqual(body["model"], MODEL)
        self.assertEqual(body["instructions"], "指示")
        # cache_control の印は落とし、画像は data URL にする
        self.assertEqual(
            body["input"],
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": "読んで"},
                        {"type": "input_image", "image_url": "data:image/png;base64,QUJD"},
                    ],
                }
            ],
        )
        self.assertIs(body["store"], False)  # 会話を OpenAI 側に残さない
        self.assertNotIn("text", body)

    def test_no_instructions_when_system_is_empty(self):
        _, _, req = self.send(response(200, ok_body()), system="")
        self.assertNotIn("instructions", req.call_args.kwargs["json"])

    def test_json_output(self):
        schema = {"type": "object", "properties": {"a": {"type": "string"}}}
        _, _, req = self.send(response(200, ok_body('{"a": "x"}')), output_format={"type": "json_schema", "schema": schema})
        fmt = req.call_args.kwargs["json"]["text"]["format"]
        self.assertEqual(fmt, {"type": "json_schema", "name": "output", "schema": schema, "strict": True})

    def test_unknown_part_is_refused(self):
        with self.assertRaises(LLMError):
            self.send(response(200, ok_body()), content=[{"type": "document", "source": {}}])

    def test_text_and_usage(self):
        details = {"cached_tokens": 400, "cache_write_tokens": 100}
        text, usage, _ = self.send(response(200, ok_body(input_tokens_details=details)))
        self.assertEqual(text, "本文")
        # input_tokens はキャッシュの読込・書込を含むので、分けて数える
        self.assertEqual(usage.input_tokens, 500)
        self.assertEqual(usage.cache_read_tokens, 400)
        self.assertEqual(usage.cache_write_tokens, 100)
        self.assertEqual(usage.output_tokens, 300)
        self.assertEqual(usage.requests, 1)
        self.assertAlmostEqual(usage.usd, (500 + 300 + 400 * 0.5 + 100 * 2.0) / 1_000_000)

    def test_usage_without_details(self):
        _, usage, _ = self.send(response(200, ok_body()))
        self.assertEqual((usage.input_tokens, usage.cache_read_tokens, usage.cache_write_tokens), (1000, 0, 0))

    def test_refusal(self):
        body = ok_body()
        body["output"][1]["content"] = [{"type": "refusal", "refusal": "できません"}]
        with self.assertRaises(LLMError):
            self.send(response(200, body))

    def test_incomplete_returns_what_was_written(self):
        body = ok_body("途中まで")
        body.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
        text, _, _ = self.send(response(200, body))
        self.assertEqual(text, "途中まで")

    def test_errors(self):
        cases = [
            (response(401, {"error": {"code": "invalid_api_key"}}), KeyRejectedError),
            (response(403, {"error": {}}), KeyRejectedError),
            (response(429, {"error": {"code": "insufficient_quota"}}), CreditError),
            (response(429, {"error": {"type": "insufficient_quota"}}), CreditError),
            (response(429, {"error": {"code": "rate_limit_exceeded"}}), RateLimitError),
            (response(500, {"error": {}}), UnavailableError),
            (response(400, {"error": {"code": "invalid_value"}}), LLMError),
            (response(502, text="<html>Bad Gateway</html>"), UnavailableError),  # JSON でない応答
        ]
        for reply, error in cases:
            with self.subTest(status=reply.status_code, error=error.__name__), self.assertRaises(error):
                self.send(reply)
        with mock.patch("httpx.request", side_effect=httpx.ConnectError("x")), self.assertRaises(UnavailableError):
            openai_api.call(MODEL, "", [{"type": "text", "text": "文"}], "p1", Usage(model=MODEL), None)

    def test_missing_key(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": ""}), self.assertRaises(MissingKeyError):
            self.send(response(200, ok_body()))

    def test_check_key(self):
        def status(code):
            with mock.patch("httpx.get", return_value=response(code, {})):
                return openai_api.check_key()

        self.assertEqual(status(200), "ok")
        self.assertEqual(status(401), "invalid")
        self.assertEqual(status(500), "unknown")
        with mock.patch("httpx.get", side_effect=httpx.ConnectError("x")):
            self.assertEqual(openai_api.check_key(), "unknown")
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            self.assertEqual(openai_api.check_key(), "missing")

    # ---- Batch（ゆっくり変換）

    def requests(self, n: int) -> list[Request]:
        return [Request(name=f"page_{i + 1:04d}.png", system="指示", content=[{"type": "text", "text": f"文{i}"}]) for i in range(n)]

    def test_submit_batch(self):
        sent = []

        def fake(method, url, **kw):
            sent.append((method, url, kw))
            if url.endswith("/files"):
                return response(200, {"id": "file-in"})
            return response(200, {"id": "batch-1", "status": "validating"})

        with mock.patch("httpx.request", side_effect=fake):
            batch_id = openai_api.submit_batch(MODEL, self.requests(2))
        self.assertEqual(batch_id, "batch-1")
        (m1, u1, kw1), (m2, u2, kw2) = sent
        self.assertEqual((m1, u1), ("POST", "https://api.openai.com/v1/files"))
        self.assertEqual(kw1["data"], {"purpose": "batch"})
        lines = [json.loads(line) for line in kw1["files"]["file"][1].getvalue().decode().splitlines()]
        self.assertEqual([line["custom_id"] for line in lines], ["r00000", "r00001"])
        self.assertTrue(all(line["url"] == "/v1/responses" and line["method"] == "POST" for line in lines))
        self.assertEqual(lines[1]["body"]["input"][0]["content"], [{"type": "input_text", "text": "文1"}])
        self.assertEqual((m2, u2), ("POST", "https://api.openai.com/v1/batches"))
        self.assertEqual(
            kw2["json"], {"input_file_id": "file-in", "endpoint": "/v1/responses", "completion_window": "24h"}
        )

    def test_batch_status(self):
        def status(state, counts):
            with mock.patch("httpx.request", return_value=response(200, {"status": state, "request_counts": counts})):
                return openai_api.batch_status("batch-1")

        running = status("in_progress", {"completed": 2, "failed": 1, "total": 5})
        self.assertEqual((running.ended, running.done), (False, 3))
        for state in ("completed", "failed", "expired", "cancelled"):
            with self.subTest(state=state):
                self.assertTrue(status(state, {}).ended)

    def test_batch_results_in_order_with_failures(self):
        def result(i, body=None, status=200, error=None):
            return {"custom_id": f"r{i:05d}", "response": {"status_code": status, "body": body or {}}, "error": error}

        refused = ok_body()
        refused["output"][1]["content"] = [{"type": "refusal", "refusal": "できません"}]
        output = [result(2, ok_body("三")), result(0, ok_body("一")), result(3, refused)]
        errors = [result(1, status=500, error={"code": "server_error"})]

        def fake(method, url, **kw):
            if url.endswith("/batches/batch-1"):
                return response(200, {"status": "completed", "output_file_id": "file-out", "error_file_id": "file-err"})
            rows = output if "file-out" in url else errors
            return response(200, text="\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")

        usage = Usage(model=MODEL)
        with mock.patch("httpx.request", side_effect=fake):
            texts = openai_api.batch_results("batch-1", self.requests(4), usage, MODEL)
        # 頼んだ順に並べ直す。失敗した分・断られた分は None
        self.assertEqual(texts, ["一", None, "三", None])
        # 料金は応答があった 3 件分を、半額で
        self.assertEqual(usage.requests, 3)
        self.assertAlmostEqual(usage.usd, 3 * (1000 + 300) / 1_000_000 * 0.5)

    def test_batch_results_without_error_file(self):
        def fake(method, url, **kw):
            if url.endswith("/batches/batch-1"):
                return response(200, {"status": "completed", "output_file_id": "file-out"})
            row = {"custom_id": "r00000", "response": {"status_code": 200, "body": ok_body()}}
            return response(200, text=json.dumps(row) + "\n")

        with mock.patch("httpx.request", side_effect=fake):
            texts = openai_api.batch_results("batch-1", self.requests(1), Usage(model=MODEL), MODEL)
        self.assertEqual(texts, ["本文"])

    def test_cancel_batch(self):
        with mock.patch("httpx.request", return_value=response(200, {"status": "cancelling"})) as req:
            openai_api.cancel_batch("batch-1")
        self.assertEqual(req.call_args.args, ("POST", "https://api.openai.com/v1/batches/batch-1/cancel"))


if __name__ == "__main__":
    unittest.main()
