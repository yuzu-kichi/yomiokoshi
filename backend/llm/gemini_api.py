"""Google の Gemini API（generateContent）で呼ぶ。SDK は使わず httpx で直接呼ぶ（入れるものを増やさないため）。

頼みごとの中身（types の説明にある Anthropic の形）は、ここで Gemini の形に直す：
  文字 {"type": "text"}  → {"text": "…"}
  画像 {"type": "image"} → {"inlineData": {"mimeType": "…", "data": "<base64>"}}
キャッシュは Gemini が自動でする（cache_control の印は使わない）。

ゆっくり変換（Batch）にはまだ対応しない（有料枠なら使えるが未実装。無料枠では使えない）。models.yaml では batch: false にする。

無料枠（支払いの設定がないプロジェクト）で呼ぶと、送った内容は Google の改良に使われ、人が読むこともある
（Gemini API の利用規約）。個人の情報や職場の資料は、無料枠には送らない。有料枠では改良に使われない。
"""

import base64
import io
import os
import re
import sys
import wave
from contextlib import contextmanager

import httpx

from .types import (
    KeyRejectedError,
    LLMError,
    MissingKeyError,
    RateLimitError,
    Request,
    UnavailableError,
    Usage,
)

KEY_ENV = "GEMINI_API_KEY"
BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
MODELS_URL = f"{BASE_URL}/models"
# 考える分（thinking）のトークンも出力の上限に入るので、Claude より多めにする
MAX_OUTPUT_TOKENS = 32000
TIMEOUT = httpx.Timeout(600, connect=15)

# 応答が止められた理由のうち、断られた・止められたとみなすもの
_BLOCKED = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY", "LANGUAGE"}


class _HTTPStatus(Exception):
    def __init__(self, response: httpx.Response) -> None:
        self.response = response
        try:
            self.error = response.json().get("error") or {}
        except ValueError:
            self.error = {}
        super().__init__(f"{response.status_code} {self.error.get('status') or ''}")

    def reasons(self) -> set[str]:
        """エラーの細目（details の reason）。キーが正しくないときは API_KEY_INVALID が入る。"""
        return {d.get("reason") for d in self.error.get("details") or [] if isinstance(d, dict) and d.get("reason")}


def _headers() -> dict:
    key = os.environ.get(KEY_ENV)
    if not key:
        raise MissingKeyError(KEY_ENV)
    return {"x-goog-api-key": key}


def _request(method: str, path: str, **kw) -> httpx.Response:
    r = httpx.request(method, f"{BASE_URL}{path}", headers=_headers(), timeout=TIMEOUT, **kw)
    if r.status_code >= 400:
        raise _HTTPStatus(r)
    return r


@contextmanager
def _translate():
    """Gemini の API のエラーを、会社に依らない形（types のエラー）に直す。"""
    try:
        yield
    except _HTTPStatus as e:
        status, code = e.response.status_code, e.error.get("status") or ""
        if status in (401, 403) or "API_KEY_INVALID" in e.reasons():
            raise KeyRejectedError(
                "API キーが正しくないため、Gemini を呼び出せませんでした。GEMINI_API_KEY を確認してください。"
                "作ったばかりのキーは、使えるようになるまで 1 分ほどかかることがあります。"
            ) from e
        if status == 429:
            raise RateLimitError(
                "Gemini の利用回数の上限に達しました（1 分あたり・1 日あたりの回数が決まっています）。"
                "少し待ってから、もう一度試してください。"
            ) from e
        if status >= 500:
            raise UnavailableError(
                "Gemini が混み合っているか、一時的に使えません。少し待ってから、もう一度試してください。"
            ) from e
        raise LLMError(f"Gemini の呼び出しに失敗しました（{status} {code}）。") from e
    except httpx.HTTPError as e:
        raise UnavailableError("Gemini につながりませんでした。少し待ってから、もう一度試してください。") from e


def check_key() -> str:
    """API キーが使えるかを、モデルの一覧を取って確かめる（料金はかからない）。

    ok（使える）、missing（入っていない）、invalid（通らない）、unknown（確かめられない）のどれか。
    """
    key = os.environ.get(KEY_ENV)
    if not key:
        return "missing"
    try:
        r = httpx.get(MODELS_URL, headers={"x-goog-api-key": key}, params={"pageSize": 1}, timeout=15)
    except httpx.HTTPError:
        return "unknown"
    if r.status_code == 200:
        return "ok"
    if r.status_code in (400, 401, 403):
        return "invalid"
    return "unknown"


# ---------------------------------------------------------------- 形の変換


def _parts(content: list[dict]) -> list[dict]:
    parts = []
    for part in content:
        if part["type"] == "text":
            parts.append({"text": part["text"]})
        elif part["type"] == "image":
            src = part["source"]
            parts.append({"inlineData": {"mimeType": src["media_type"], "data": src["data"]}})
        else:
            raise LLMError(f"Gemini に渡せない部品です: {part['type']}")
    return parts


def _body(system: str, content: list[dict], output_format: dict | None) -> dict:
    config: dict = {"maxOutputTokens": MAX_OUTPUT_TOKENS}
    if output_format:
        # 中立の形 {"type": "json_schema", "schema": …} を、Gemini の JSON の出力にする
        config["responseMimeType"] = "application/json"
        config["responseJsonSchema"] = output_format["schema"]
    body: dict = {
        "contents": [{"role": "user", "parts": _parts(content)}],
        "generationConfig": config,
    }
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    return body


def _add_usage(usage: Usage, model: str, body: dict) -> None:
    """料金は頼んだモデル（models.yaml の id）で計算する。

    promptTokenCount はキャッシュから読んだ分も含むので分けて足す。考えた分（thoughtsTokenCount）は出力として払う。
    """
    u = body.get("usageMetadata") or {}
    cached = u.get("cachedContentTokenCount") or 0
    plain = max(0, (u.get("promptTokenCount") or 0) - cached)
    output = (u.get("candidatesTokenCount") or 0) + (u.get("thoughtsTokenCount") or 0)
    usage.add(model, plain, output, cached, 0)


def _text(name: str, body: dict) -> str:
    blocked = (body.get("promptFeedback") or {}).get("blockReason")
    if blocked:
        raise LLMError(f"{name}: Gemini が応答を断りました（{blocked}）")
    candidates = body.get("candidates") or []
    if not candidates:
        raise LLMError(f"{name}: Gemini から応答がありませんでした")
    first = candidates[0]
    # 考えた途中の文（thought）は本文に入れない
    text = "".join(
        p.get("text") or "" for p in (first.get("content") or {}).get("parts") or [] if not p.get("thought")
    ).strip()
    reason = first.get("finishReason")
    if reason in _BLOCKED and not text:
        raise LLMError(f"{name}: Gemini が応答を断りました（{reason}）")
    if reason == "MAX_TOKENS":
        print(f"警告: {name} の出力が途中で終わりました（{reason}）", file=sys.stderr)
    return text


def call(model: str, system: str, content: list[dict], name: str, usage: Usage, output_format: dict | None) -> str:
    with _translate():
        body = _request("POST", f"/models/{model}:generateContent", json=_body(system, content, output_format)).json()
    _add_usage(usage, model, body)
    u = body.get("usageMetadata") or {}
    print(
        f"{name}: 入力 {u.get('promptTokenCount')} / 出力 {u.get('candidatesTokenCount')}"
        f"（考えた分 {u.get('thoughtsTokenCount') or 0}）/ キャッシュ読込 {u.get('cachedContentTokenCount') or 0} トークン",
        file=sys.stderr,
    )
    return _text(name, body)


# ---------------------------------------------------------------- 音声（読み上げテキストを声にする）

# 声（Gemini が用意している声の名前）
VOICE = "Kore"


def speak(model: str, text: str, name: str, usage: Usage) -> tuple[bytes, int]:
    """text をそのまま読ませる。返すのは PCM（16 ビット・モノラル）と標本化周波数。音声の分は出力として払う。"""
    body = {
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": VOICE}}},
        },
    }
    with _translate():
        reply = _request("POST", f"/models/{model}:generateContent", json=body).json()
    _add_usage(usage, model, reply)
    u = reply.get("usageMetadata") or {}
    print(f"{name}: 入力 {u.get('promptTokenCount')} / 音声 {u.get('candidatesTokenCount')} トークン", file=sys.stderr)
    blocked = (reply.get("promptFeedback") or {}).get("blockReason")
    if blocked:
        raise LLMError(f"{name}: Gemini が応答を断りました（{blocked}）")
    first = (reply.get("candidates") or [{}])[0]
    data = next(
        (p["inlineData"] for p in (first.get("content") or {}).get("parts") or [] if p.get("inlineData")), None
    )
    if data is None:
        raise LLMError(f"{name}: Gemini から音声が返りませんでした（{first.get('finishReason') or '理由不明'}）")
    if first.get("finishReason") == "MAX_TOKENS":
        print(f"警告: {name} の音声が途中で終わりました（MAX_TOKENS）", file=sys.stderr)
    return _pcm(base64.b64decode(data["data"]), data.get("mimeType") or "")


def _pcm(audio: bytes, mime: str) -> tuple[bytes, int]:
    """WAV（ヘッダー付き）か、ヘッダーのない PCM（audio/L16;rate=24000 など）を、PCM と標本化周波数にする。"""
    if audio[:4] == b"RIFF":
        with wave.open(io.BytesIO(audio)) as w:
            if w.getsampwidth() != 2 or w.getnchannels() != 1:
                raise LLMError("Gemini から思わぬ形の音声が返りました。")
            return w.readframes(w.getnframes()), w.getframerate()
    rate = re.search(r"rate=(\d+)", mime)
    return audio, int(rate.group(1)) if rate else 24000


# ---------------------------------------------------------------- ゆっくり変換（対応しない）

_NO_BATCH = "Gemini ではゆっくり変換は使えません。通常の変換を選んでください。"


def submit_batch(model: str, requests: list[Request]) -> str:
    raise LLMError(_NO_BATCH)


def batch_status(batch_id: str):
    raise LLMError(_NO_BATCH)


def batch_results(batch_id: str, requests: list[Request], usage: Usage, model: str) -> list[str | None]:
    raise LLMError(_NO_BATCH)


def cancel_batch(batch_id: str) -> None:
    raise LLMError(_NO_BATCH)
