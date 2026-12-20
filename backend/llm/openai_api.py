"""OpenAI の API（Responses API）で呼ぶ。SDK は使わず httpx で直接呼ぶ（入れるものを増やさないため）。

頼みごとの中身（types の説明にある Anthropic の形）は、ここで OpenAI の形に直す：
  文字 {"type": "text"}  → {"type": "input_text"}
  画像 {"type": "image"} → {"type": "input_image", "image_url": "data:…;base64,…"}
キャッシュは OpenAI が自動でする（cache_control の印は使わない）。
"""

import io
import json
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass

import httpx

from .types import (
    CreditError,
    KeyRejectedError,
    LLMError,
    MissingKeyError,
    RateLimitError,
    Request,
    UnavailableError,
    Usage,
)

KEY_ENV = "OPENAI_API_KEY"
BASE_URL = "https://api.openai.com/v1"
MODELS_URL = f"{BASE_URL}/models"
# 考える分（reasoning）のトークンも出力の上限に入るので、Claude より多めにする
MAX_OUTPUT_TOKENS = 32000
EFFORT = "medium"
BATCH_DISCOUNT = 0.5  # ゆっくり変換（Batch API）は半額
TIMEOUT = httpx.Timeout(600, connect=15)

# 残高・使用上限に関わる 429 のコード（待っても直らない）
_CREDIT_CODES = {
    "credit_balance_exhausted",
    "insufficient_quota",
    "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded",
    "api_key_spend_limit_exceeded",
    "organization_usage_limit_exceeded",
}


class _HTTPStatus(Exception):
    def __init__(self, response: httpx.Response) -> None:
        self.response = response
        try:
            self.error = response.json().get("error") or {}
        except ValueError:
            self.error = {}
        super().__init__(f"{response.status_code} {self.error.get('code') or ''}")


def _headers() -> dict:
    key = os.environ.get(KEY_ENV)
    if not key:
        raise MissingKeyError(KEY_ENV)
    return {"Authorization": f"Bearer {key}"}


def _request(method: str, path: str, **kw) -> httpx.Response:
    r = httpx.request(method, f"{BASE_URL}{path}", headers=_headers(), timeout=TIMEOUT, **kw)
    if r.status_code >= 400:
        raise _HTTPStatus(r)
    return r


@contextmanager
def _translate():
    """OpenAI の API のエラーを、会社に依らない形（types のエラー）に直す。"""
    try:
        yield
    except _HTTPStatus as e:
        status, code, kind = e.response.status_code, e.error.get("code") or "", e.error.get("type") or ""
        if status in (401, 403):
            raise KeyRejectedError(
                "API キーが正しくないため、OpenAI を呼び出せませんでした。OPENAI_API_KEY を確認してください。"
            ) from e
        if status == 429 and (code in _CREDIT_CODES or kind == "insufficient_quota"):
            raise CreditError(
                "OpenAI のクレジット残高が足りないか、使用額の上限に達したため、呼び出せませんでした。"
                "OpenAI の管理画面の「Billing」「Limits」を確認してください。"
            ) from e
        if status == 429:
            raise RateLimitError("OpenAI の利用回数の上限に達しました。少し待ってから、もう一度試してください。") from e
        if status >= 500:
            raise UnavailableError(
                "OpenAI が混み合っているか、一時的に使えません。少し待ってから、もう一度試してください。"
            ) from e
        raise LLMError(f"OpenAI の呼び出しに失敗しました（{status} {code}）。") from e
    except httpx.HTTPError as e:
        raise UnavailableError("OpenAI につながりませんでした。少し待ってから、もう一度試してください。") from e


def check_key() -> str:
    """API キーが使えるかを、モデルの一覧を取って確かめる（料金はかからない）。

    ok（使える）、missing（入っていない）、invalid（通らない）、unknown（確かめられない）のどれか。
    """
    key = os.environ.get(KEY_ENV)
    if not key:
        return "missing"
    try:
        r = httpx.get(MODELS_URL, headers={"Authorization": f"Bearer {key}"}, timeout=15)
    except httpx.HTTPError:
        return "unknown"
    if r.status_code in (401, 403):
        return "invalid"
    return "ok" if r.status_code == 200 else "unknown"


# ---------------------------------------------------------------- 形の変換


def _content(content: list[dict]) -> list[dict]:
    parts = []
    for part in content:
        if part["type"] == "text":
            parts.append({"type": "input_text", "text": part["text"]})
        elif part["type"] == "image":
            src = part["source"]
            parts.append({"type": "input_image", "image_url": f"data:{src['media_type']};base64,{src['data']}"})
        else:
            raise LLMError(f"OpenAI に渡せない部品です: {part['type']}")
    return parts


def _body(model: str, system: str, content: list[dict], output_format: dict | None) -> dict:
    body: dict = {
        "model": model,
        "input": [{"role": "user", "content": _content(content)}],
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "reasoning": {"effort": EFFORT},
        "store": False,  # 会話を OpenAI 側に残さない
    }
    if system:
        body["instructions"] = system
    if output_format:
        # 中立の形 {"type": "json_schema", "schema": …} を、Responses API の text.format にする
        body["text"] = {
            "format": {"type": "json_schema", "name": "output", "schema": output_format["schema"], "strict": True}
        }
    return body


def _add_usage(usage: Usage, model: str, body: dict, discount: float = 1.0) -> None:
    """料金は頼んだモデル（models.yaml の id）で計算する（応答の model は日付付きの名前になるため）。

    input_tokens はキャッシュから読んだ分・キャッシュに書いた分も含むので、分けて足す。
    """
    u = body.get("usage") or {}
    details = u.get("input_tokens_details") or {}
    cached = details.get("cached_tokens") or 0
    written = details.get("cache_write_tokens") or 0
    plain = max(0, (u.get("input_tokens") or 0) - cached - written)
    usage.add(model, plain, u.get("output_tokens") or 0, cached, written, discount)


def _text(name: str, body: dict) -> str:
    texts, refusals = [], []
    for item in body.get("output") or []:
        if item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if part.get("type") == "output_text":
                texts.append(part.get("text") or "")
            elif part.get("type") == "refusal":
                refusals.append(part.get("refusal") or "")
    if refusals and not "".join(texts).strip():
        raise LLMError(f"{name}: OpenAI が応答を断りました")
    reason = (body.get("incomplete_details") or {}).get("reason")
    if body.get("status") == "incomplete":
        print(f"警告: {name} の出力が途中で終わりました（{reason}）", file=sys.stderr)
    return "".join(texts).strip()


def call(model: str, system: str, content: list[dict], name: str, usage: Usage, output_format: dict | None) -> str:
    with _translate():
        body = _request("POST", "/responses", json=_body(model, system, content, output_format)).json()
    _add_usage(usage, model, body)
    u = body.get("usage") or {}
    print(
        f"{name}: 入力 {u.get('input_tokens')} / 出力 {u.get('output_tokens')} / "
        f"キャッシュ読込 {(u.get('input_tokens_details') or {}).get('cached_tokens') or 0} トークン",
        file=sys.stderr,
    )
    return _text(name, body)


# ---------------------------------------------------------------- Batch API（ゆっくり変換）


@dataclass
class BatchStatus:
    ended: bool
    done: int  # 終わった件数（成功・失敗を合わせて）


_ENDED = {"completed", "failed", "expired", "cancelled"}


def _custom_id(i: int) -> str:
    return f"r{i:05d}"


def submit_batch(model: str, requests: list[Request]) -> str:
    """ファイルにまとめて送り、Batch の番号を返す。中身は call と同じ。"""
    lines = [
        json.dumps(
            {
                "custom_id": _custom_id(i),
                "method": "POST",
                "url": "/v1/responses",
                "body": _body(model, r.system, r.content, None),
            },
            ensure_ascii=False,
        )
        for i, r in enumerate(requests)
    ]
    data = ("\n".join(lines) + "\n").encode()
    with _translate():
        file_id = _request(
            "POST", "/files", data={"purpose": "batch"}, files={"file": ("batch.jsonl", io.BytesIO(data))}
        ).json()["id"]
        batch = _request(
            "POST",
            "/batches",
            json={"input_file_id": file_id, "endpoint": "/v1/responses", "completion_window": "24h"},
        ).json()
    return batch["id"]


def batch_status(batch_id: str) -> BatchStatus:
    with _translate():
        batch = _request("GET", f"/batches/{batch_id}").json()
    c = batch.get("request_counts") or {}
    return BatchStatus(batch["status"] in _ENDED, (c.get("completed") or 0) + (c.get("failed") or 0))


def _lines(file_id: str | None) -> list[dict]:
    if not file_id:
        return []
    text = _request("GET", f"/files/{file_id}/content").text
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def batch_results(batch_id: str, requests: list[Request], usage: Usage, model: str) -> list[str | None]:
    """結果を、頼んだ順の文章にする。失敗した・断られた分は None（頼み直すかは呼ぶ側が決める）。"""
    texts: list[str | None] = [None] * len(requests)
    with _translate():
        batch = _request("GET", f"/batches/{batch_id}").json()
        results = _lines(batch.get("output_file_id")) + _lines(batch.get("error_file_id"))
    for result in results:
        i = int(result["custom_id"][1:])
        response = result.get("response") or {}
        body = response.get("body") or {}
        if result.get("error") or response.get("status_code") != 200:
            print(f"ゆっくり変換: {requests[i].name} は失敗しました（{result.get('error') or response.get('status_code')}）", file=sys.stderr)
            continue
        _add_usage(usage, model, body, BATCH_DISCOUNT)
        try:
            texts[i] = _text(requests[i].name, body)
        except LLMError:
            print(f"ゆっくり変換: {requests[i].name} は断られました", file=sys.stderr)
    return texts


def cancel_batch(batch_id: str) -> None:
    with _translate():
        _request("POST", f"/batches/{batch_id}/cancel")
