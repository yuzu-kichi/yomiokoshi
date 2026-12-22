"""Anthropic の API の呼び出し（llm/anthropic_api.py）のテスト。API は呼ばず、応答を偽物にする。"""

import unittest
from types import SimpleNamespace
from unittest import mock

# llm は、読み込んだときに models.yaml の場所を決める。このファイルはいちばん先に読まれるので、test_api の設定（テスト用の
# models.yaml）が先に効くように、test_api を読んでから llm を読む
import tests.test_api  # noqa: F401
from llm import anthropic_api
from llm.types import LLMError, Usage


def response(stop_reason: str, text: str = "") -> SimpleNamespace:
    usage = SimpleNamespace(
        input_tokens=10, output_tokens=5, cache_read_input_tokens=0, cache_creation_input_tokens=0
    )
    content = [SimpleNamespace(type="thinking", thinking="")]  # 考えた分が先に来ることがある
    if text:
        content.append(SimpleNamespace(type="text", text=text))
    return SimpleNamespace(stop_reason=stop_reason, model="claude-sonnet-5-6", usage=usage, content=content)


class AnthropicTest(unittest.TestCase):
    def call(self, reply: SimpleNamespace, usage: Usage) -> str:
        client = mock.Mock()
        client.beta.messages.create.return_value = reply
        with mock.patch.object(anthropic_api, "client", return_value=client):
            return anthropic_api.call("claude-sonnet-5-6", "指示", [], "p1", usage, {"type": "json_schema"})

    def test_reads_only_the_text(self):
        self.assertEqual(self.call(response("end_turn", '{"a": 1}'), Usage()), '{"a": 1}')

    def test_refusal_and_broken_schema_are_errors_but_counted(self):
        for reason, message in (("refusal", "断りました"), ("schema_enforcement_failed", "決められた形")):
            with self.subTest(reason):
                usage = Usage()
                with self.assertRaisesRegex(LLMError, message):
                    self.call(response(reason), usage)
                self.assertGreater(usage.usd, 0)  # 失敗しても料金はかかる


if __name__ == "__main__":
    unittest.main()
