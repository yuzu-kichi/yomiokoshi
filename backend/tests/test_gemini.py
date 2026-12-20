"""Gemini の呼び出し（llm/gemini_api.py）のテスト。本物の API は呼ばない（httpx を偽物にする）。

    python -m unittest tests.test_gemini -v
"""

import os
import unittest
from unittest import mock

import httpx

from llm import gemini_api
from llm.types import KeyRejectedError, LLMError, MissingKeyError, RateLimitError, UnavailableError, Usage

MODEL = "gemini-test"
IMAGE = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}


def response(status: int, body: dict) -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("POST", "https://example.invalid/"))


def ok_body(text: str = "本文", **usage) -> dict:
    return {
        "candidates": [{"content": {"parts": [{"text": "考え中", "thought": True}, {"text": text}]}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 200, "thoughtsTokenCount": 50, **usage},
    }


class GeminiTest(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"})
        env.start()
        self.addCleanup(env.stop)
        # 料金は登録の有無に依らず計算できるよう、ここでは 1 ドル / 100 万トークン（入力・出力・キャッシュとも）にする
        price = mock.patch("llm.types.registry.price", return_value=mock.Mock(input=1.0, output=1.0, cache_read=0.5, cache_write=1.0))
        price.start()
        self.addCleanup(price.stop)

    def send(self, reply: httpx.Response, content=None, output_format=None, system="指示"):
        with mock.patch("httpx.request", return_value=reply) as req:
            usage = Usage(model=MODEL)
            text = gemini_api.call(MODEL, system, content or [{"type": "text", "text": "文"}], "p1", usage, output_format)
        return text, usage, req

    def test_request_shape(self):
        content = [{"type": "text", "text": "読んで", "cache_control": {"type": "ephemeral"}}, IMAGE]
        _, _, req = self.send(response(200, ok_body()), content=content)
        method, url = req.call_args.args
        kw = req.call_args.kwargs
        self.assertEqual(method, "POST")
        self.assertTrue(url.endswith(f"/models/{MODEL}:generateContent"))
        self.assertEqual(kw["headers"], {"x-goog-api-key": "test-key"})
        body = kw["json"]
        self.assertEqual(body["systemInstruction"], {"parts": [{"text": "指示"}]})
        self.assertEqual(
            body["contents"],
            [{"role": "user", "parts": [{"text": "読んで"}, {"inlineData": {"mimeType": "image/png", "data": "QUJD"}}]}],
        )
        self.assertNotIn("responseMimeType", body["generationConfig"])

    def test_json_output(self):
        schema = {"type": "object", "properties": {"a": {"type": "string"}}}
        _, _, req = self.send(response(200, ok_body('{"a": "x"}')), output_format={"type": "json_schema", "schema": schema})
        config = req.call_args.kwargs["json"]["generationConfig"]
        self.assertEqual(config["responseMimeType"], "application/json")
        self.assertEqual(config["responseJsonSchema"], schema)

    def test_text_skips_thoughts_and_counts_usage(self):
        text, usage, _ = self.send(response(200, ok_body(cachedContentTokenCount=400)))
        self.assertEqual(text, "本文")
        self.assertEqual(usage.input_tokens, 600)  # キャッシュから読んだ分を除く
        self.assertEqual(usage.cache_read_tokens, 400)
        self.assertEqual(usage.output_tokens, 250)  # 考えた分も出力として払う
        self.assertAlmostEqual(usage.usd, (600 + 250 + 400 * 0.5) / 1_000_000)

    def test_refusals(self):
        with self.assertRaises(LLMError):
            self.send(response(200, {"promptFeedback": {"blockReason": "SAFETY"}}))
        with self.assertRaises(LLMError):
            self.send(response(200, {"candidates": [{"content": {"parts": []}, "finishReason": "RECITATION"}]}))
        with self.assertRaises(LLMError):
            self.send(response(200, {"candidates": []}))

    def test_errors(self):
        invalid = {"error": {"status": "INVALID_ARGUMENT", "details": [{"reason": "API_KEY_INVALID"}]}}
        cases = [
            (response(400, invalid), KeyRejectedError),
            (response(403, {"error": {"status": "PERMISSION_DENIED"}}), KeyRejectedError),
            (response(429, {"error": {"status": "RESOURCE_EXHAUSTED"}}), RateLimitError),
            (response(503, {"error": {"status": "UNAVAILABLE"}}), UnavailableError),
            (response(400, {"error": {"status": "INVALID_ARGUMENT"}}), LLMError),
        ]
        for reply, error in cases:
            with self.subTest(status=reply.status_code), self.assertRaises(error):
                self.send(reply)
        with mock.patch("httpx.request", side_effect=httpx.ConnectError("x")), self.assertRaises(UnavailableError):
            gemini_api.call(MODEL, "", [{"type": "text", "text": "文"}], "p1", Usage(model=MODEL), None)

    def test_missing_key(self):
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}), self.assertRaises(MissingKeyError):
            self.send(response(200, ok_body()))

    def test_check_key(self):
        def status(code):
            with mock.patch("httpx.get", return_value=response(code, {})):
                return gemini_api.check_key()

        self.assertEqual(status(200), "ok")
        self.assertEqual(status(400), "invalid")
        self.assertEqual(status(500), "unknown")
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            self.assertEqual(gemini_api.check_key(), "missing")

    def test_no_batch(self):
        with self.assertRaises(LLMError):
            gemini_api.submit_batch(MODEL, [])


if __name__ == "__main__":
    unittest.main()
