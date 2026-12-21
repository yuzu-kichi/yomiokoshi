"""偽の LLM。本物の会社（anthropic_api など）と同じ関数を持ち、お金はかからない。

2 つの使い方がある。
- 開発用（PROVIDER）：models.yaml に provider: fake と書いたモデル。画面のアドレスに ?fake=1 を付けたときだけ選べる。
  決まった文を返し、使ったことにする量を、頼みごとの大きさから本物に近い形で足す（見積もりと同じ考え方）。
  待ち時間や、途中から多く使ったことにする動きは、models.yaml の fake: の下に書く。
- テスト用（FakeProvider()）：tests が本物の会社の代わりに差し込む。使用量は 1 回 100 入力・50 出力トークンに決め打ち。
  fail に例外を入れると、次の呼び出しでそれを投げる。
"""

import json
import math
import re
import struct
import threading
import time

from . import registry
from .anthropic_api import BATCH_DISCOUNT, BatchStatus

# テスト用の使用量（1 回分）
INPUT_TOKENS = 100
OUTPUT_TOKENS = 50
# 見積もりの「いちばん高い場合」に使う、1 回で書ける出力トークン数
MAX_OUTPUT_TOKENS = 16000

# 開発用の使用量の目安（estimate.py の係数と同じ考え方）：画像 1 枚ごとの分、文字 1 字あたりの入力と出力
IMAGE_TOKENS = 3300
INPUT_PER_CHAR = 1.6
OUTPUT_PER_CHAR = 0.95
# 音声：1 分で読む字数と、音声 1 秒あたりのトークン数（speech.py と同じ）。返す音声は短い音（本物の長さにはしない）
SPEECH_CHARS_PER_MINUTE = 340
SPEECH_INPUT_PER_CHAR = 0.5
AUDIO_TOKENS_PER_SECOND = 25
SAMPLE_RATE = 24000


class FakeProvider:
    def __init__(self, realistic: bool = False) -> None:
        self.realistic = realistic  # 使用量を頼みごとの大きさから出すか（開発用）。false ならテスト用の決め打ち
        self.reset()

    def reset(self) -> None:
        self.calls: list[dict] = []
        self.fail: Exception | None = None
        self.key_status = "ok"
        self.chat_edits: list[dict] = []  # チャットで返す編集（old → new）
        self.lang = "ja"  # 原文の言語の判定で返す言語
        self.lang_calls: list[dict] = []  # 原文の言語の判定（変換の呼び出しとは分けて数える）
        self.lang_fail: Exception | None = None
        self.speech_calls: list[dict] = []  # 音声を作る呼び出し（変換の呼び出しとは分けて数える）
        self.names: dict[str, dict] = {}  # 言語の名前の確認で返す答え（入力された名前 → 返事）。ないものは unknown
        self.name_calls: list[dict] = []
        self.batches: dict[str, list] = {}
        self.canceled: list[str] = []
        self._lock = threading.Lock()

    def _take_failure(self) -> None:
        if self.fail is not None:
            e, self.fail = self.fail, None
            raise e

    def _settings(self, model: str) -> registry.FakeSettings | None:
        m = registry.find(model)
        return m.fake if m else None

    def _tokens(self, model: str, system: str, content: list[dict], usage, name: str = "") -> tuple[int, int]:
        """使ったことにするトークン数（入力・出力）。"""
        if not self.realistic:
            return INPUT_TOKENS, OUTPUT_TOKENS
        chars = sum(len(c.get("text", "")) for c in content if c.get("type") == "text")
        images = sum(1 for c in content if c.get("type") == "image")
        input_tokens = int(len(system) + images * IMAGE_TOKENS + chars * INPUT_PER_CHAR)
        output_tokens = int(max(chars, 200) * OUTPUT_PER_CHAR)
        settings = self._settings(model)
        if settings and settings.costly_from:
            # ページの画像（page_0003.png など）ならそのページ番号、翻訳の区切りならその番号、ほかは同じ usage の中で
            # 何回目の呼び出しかを数え、決めた回から多く使ったことにする（ページ・区切りごとに usage が分かれるので、番号で数える）
            page = re.fullmatch(r"page_(\d+)\.\w+", name)
            part = re.fullmatch(r"[\w-]+_(\d{4})_\d+", name)  # 翻訳の区切り（en_0003_0 など。番号は 0 から）
            with self._lock:
                n = getattr(usage, "_fake_calls", 0) + 1
                usage._fake_calls = n
            if page:
                n = int(page.group(1))
            elif part:
                n = int(part.group(1)) + 1
            if n >= settings.costly_from:
                input_tokens = int(input_tokens * settings.costly_scale)
                output_tokens = int(output_tokens * settings.costly_scale)
        return input_tokens, output_tokens

    # ---- すぐ返事を待つ呼び出し

    def call(self, model, system, content, name, usage, output_format):
        if output_format and "lang" in output_format["schema"]["properties"]:
            return self._detect_language(model, content, usage)
        if output_format and "candidates" in output_format["schema"]["properties"]:
            return self._language_name(model, content, usage)
        self._take_failure()
        settings = self._settings(model)
        if settings and settings.delay:
            time.sleep(settings.delay)
        with self._lock:
            self.calls.append(
                {"model": model, "name": name, "system": system, "content": content, "structured": bool(output_format)}
            )
        usage.add(model, *self._tokens(model, system, content, usage, name))
        if output_format:
            return json.dumps({"reply": "直しました。", "edits": self.chat_edits}, ensure_ascii=False)
        return f"【{model}】{name} を読み上げ用にしました。"

    # ---- 音声

    def speak(self, model, text, name, usage) -> tuple[bytes, int]:
        """短い音（開発用は 0.5 秒の「ピッ」、テスト用は 0.1 秒の無音）を返す。使用量は読む長さから出す（開発用）。"""
        self._take_failure()
        settings = self._settings(model)
        if settings and settings.delay:
            time.sleep(settings.delay)
        with self._lock:
            self.speech_calls.append({"model": model, "name": name, "text": text})
        if not self.realistic:
            usage.add(model, INPUT_TOKENS, OUTPUT_TOKENS)
            return b"\0\0" * (SAMPLE_RATE // 10), SAMPLE_RATE
        chars = len(re.sub(r"\s", "", text))
        seconds = chars / SPEECH_CHARS_PER_MINUTE * 60
        scale = 1.0
        part = re.fullmatch(r"speech_(\d{4})", name)  # 音声の区切り（speech_0003。番号は 0 から）
        if settings and settings.costly_from and part and int(part.group(1)) + 1 >= settings.costly_from:
            scale = settings.costly_scale
        usage.add(model, int(chars * SPEECH_INPUT_PER_CHAR), int(seconds * AUDIO_TOKENS_PER_SECOND * scale))
        beep = b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * 880 * i / SAMPLE_RATE))) for i in range(SAMPLE_RATE // 2)
        )
        return beep, SAMPLE_RATE

    def _detect_language(self, model, content, usage) -> str:
        if self.lang_fail is not None:
            e, self.lang_fail = self.lang_fail, None
            raise e
        with self._lock:
            self.lang_calls.append({"model": model, "content": content})
        usage.add(model, INPUT_TOKENS, OUTPUT_TOKENS)
        return json.dumps({"lang": self.lang})

    def _language_name(self, model, content, usage) -> str:
        name = content[0]["text"]
        with self._lock:
            self.name_calls.append({"model": model, "name": name})
        usage.add(model, INPUT_TOKENS, OUTPUT_TOKENS)
        empty = {"code": "", "label": "", "page": "", "slide": "", "figure": "", "candidates": []}
        return json.dumps({**empty, "status": "unknown", **self.names.get(name, {})}, ensure_ascii=False)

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
            usage.add(model, *self._tokens(model, r.system, r.content, usage), discount=BATCH_DISCOUNT)
            texts.append(f"【{model}・ゆっくり】{r.name} を読み上げ用にしました。")
        return texts

    def cancel_batch(self, batch_id) -> None:
        self.canceled.append(batch_id)


# 開発用（models.yaml の provider: fake のモデル）
PROVIDER = FakeProvider(realistic=True)
