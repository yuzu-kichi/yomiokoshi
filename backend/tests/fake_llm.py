"""テスト用の偽物の LLM。本物の会社（anthropic_api など）と同じ関数を持ち、お金はかからない。

決まった文を返し、使用量（100 入力・50 出力トークン）を足す。fail に例外を入れると、次の呼び出しでそれを投げる。
"""

import json
import threading

from llm.anthropic_api import BATCH_DISCOUNT, BatchStatus

INPUT_TOKENS = 100
OUTPUT_TOKENS = 50


class FakeProvider:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.calls: list[dict] = []
        self.fail: Exception | None = None
        self.key_status = "ok"
        self.chat_edits: list[dict] = []  # チャットで返す編集（old → new）
        self.batches: dict[str, list] = {}
        self.canceled: list[str] = []
        self._lock = threading.Lock()

    def _take_failure(self) -> None:
        if self.fail is not None:
            e, self.fail = self.fail, None
            raise e

    # ---- すぐ返事を待つ呼び出し

    def call(self, model, system, content, name, usage, output_format):
        self._take_failure()
        with self._lock:
            self.calls.append({"model": model, "name": name, "content": content, "structured": bool(output_format)})
        usage.add(model, INPUT_TOKENS, OUTPUT_TOKENS)
        if output_format:
            return json.dumps({"reply": "直しました。", "edits": self.chat_edits}, ensure_ascii=False)
        return f"【{model}】{name} を読み上げ用にしました。"

    def check_key(self) -> str:
        return self.key_status

    # ---- ゆっくり変換

    def submit_batch(self, model, requests) -> str:
        self._take_failure()
        batch_id = f"fakebatch-{len(self.batches) + 1}"
        self.batches[batch_id] = [(model, r) for r in requests]
        return batch_id

    def batch_status(self, batch_id) -> BatchStatus:
        n = len(self.batches[batch_id])
        return BatchStatus(ended=True, done=n)

    def batch_results(self, batch_id, requests, usage, model=""):
        texts = []
        for model, r in self.batches[batch_id]:
            usage.add(model, INPUT_TOKENS, OUTPUT_TOKENS, discount=BATCH_DISCOUNT)
            texts.append(f"【{model}・ゆっくり】{r.name} を読み上げ用にしました。")
        return texts

    def cancel_batch(self, batch_id) -> None:
        self.canceled.append(batch_id)


