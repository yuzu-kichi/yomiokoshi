"""テスト用の偽物の LLM（中身は llm/fake_api.py）。本物の会社の代わりに差し込む。お金はかからない。"""

from llm.fake_api import INPUT_TOKENS, OUTPUT_TOKENS, FakeProvider

__all__ = ["INPUT_TOKENS", "OUTPUT_TOKENS", "FakeProvider"]


