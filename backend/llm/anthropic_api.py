"""Anthropic の API（Claude）で呼ぶ。"""

import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass

import anthropic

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

KEY_ENV = "ANTHROPIC_API_KEY"
MAX_TOKENS = 16000
EFFORT = "medium"
BATCH_DISCOUNT = 0.5  # ゆっくり変換（Batch API）は半額

_client: anthropic.Anthropic | None = None


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        if not os.environ.get(KEY_ENV):
            raise MissingKeyError
        _client = anthropic.Anthropic()
    return _client


@contextmanager
def _translate():
    """Anthropic の API のエラーを、会社に依らない形（types のエラー）に直す。"""
    try:
        yield
    except anthropic.AuthenticationError as e:
        raise KeyRejectedError(
            "API キーが正しくないため、Claude を呼び出せませんでした。ANTHROPIC_API_KEY を確認してください。"
        ) from e
    except anthropic.BadRequestError as e:
        # 残高切れは 400 で "Your credit balance is too low to access the Anthropic API" が返る
        if "credit balance" in str(e).lower():
            raise CreditError(
                "API のクレジット残高が足りないため、Claude を呼び出せませんでした。"
                "Claude Console の「Billing」でクレジットを追加してください。"
            ) from e
        raise LLMError(f"Claude の呼び出しに失敗しました（{type(e).__name__}）。") from e
    except anthropic.RateLimitError as e:
        raise RateLimitError("Claude の利用回数の上限に達しました。少し待ってから、もう一度試してください。") from e
    except anthropic.InternalServerError as e:
        raise UnavailableError("Claude が混み合っているか、一時的に使えません。少し待ってから、もう一度試してください。") from e
    except anthropic.APIError as e:
        raise LLMError(f"Claude の呼び出しに失敗しました（{type(e).__name__}）。") from e


def check_key() -> str:
    """API キーが使えるかを確かめる。モデルの一覧を取るだけなので、料金はかからない。

    ok（使える）、missing（入っていない）、invalid（通らない）、unknown（確かめられない）のどれか。
    クレジットの残高は、ふつうの API キーでは調べられないので、ここでは分からない。
    """
    if not os.environ.get(KEY_ENV):
        return "missing"
    try:
        client().with_options(timeout=15, max_retries=0).models.list(limit=1)
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
        return "invalid"
    except anthropic.APIError:
        return "unknown"
    return "ok"


def _system(system: str):
    if not system:
        return anthropic.NOT_GIVEN
    # 指示文（system）は毎回同じなのでキャッシュする。ページごとに呼ぶ変換では、
    # 2 回目以降の指示文の入力が 1/20 の料金になる（512 トークン以上でキャッシュされる）。
    return [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]


def _add_usage(usage: Usage, model: str, u, discount: float = 1.0) -> None:
    usage.add(
        model,
        u.input_tokens,
        u.output_tokens,
        u.cache_read_input_tokens or 0,
        u.cache_creation_input_tokens or 0,
        discount,
    )


def call(model: str, system: str, content: list[dict], name: str, usage: Usage, output_format: dict | None) -> str:
    output_config: dict = {"effort": EFFORT}
    if output_format:
        output_config["format"] = output_format
    with _translate():
        response = client().beta.messages.create(
            model=model,
            max_tokens=MAX_TOKENS,
            # 断られたときに、API が別のモデルで応答し直す（料金は応答したモデルで計算する）
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config=output_config,
            system=_system(system),
            messages=[{"role": "user", "content": content}],
        )
    _add_usage(usage, response.model, response.usage)
    if response.stop_reason == "refusal":
        raise LLMError(f"{name}: Claude が応答を断りました")
    if response.stop_reason == "schema_enforcement_failed":  # output_format の形で書けなかった（Sonnet 5.6 から）
        raise LLMError(f"{name}: Claude が決められた形で答えられませんでした。もう一度試してください。")
    if response.stop_reason == "max_tokens":
        print(f"警告: {name} の出力が上限で途切れました", file=sys.stderr)
    u = response.usage
    print(
        f"{name}: 入力 {u.input_tokens} / 出力 {u.output_tokens} / "
        f"キャッシュ読込 {u.cache_read_input_tokens or 0} トークン",
        file=sys.stderr,
    )
    return "".join(b.text for b in response.content if b.type == "text").strip()


# ---------------------------------------------------------------- Batch API（ゆっくり変換）


@dataclass
class BatchStatus:
    ended: bool
    done: int  # 終わった件数（成功・失敗・取り消し・期限切れを合わせて）


def _custom_id(i: int) -> str:
    return f"r{i:05d}"


def submit_batch(model: str, requests: list[Request]) -> str:
    """まとめて送り、Batch の番号を返す。中身は call と同じ。Batch API はモデルの自動切り替え（fallbacks）を使えない。"""
    params = [
        {
            "custom_id": _custom_id(i),
            "params": {
                "model": model,
                "max_tokens": MAX_TOKENS,
                "output_config": {"effort": EFFORT},
                "system": _system(r.system),
                "messages": [{"role": "user", "content": r.content}],
            },
        }
        for i, r in enumerate(requests)
    ]
    with _translate():
        return client().messages.batches.create(requests=params).id


def batch_status(batch_id: str) -> BatchStatus:
    with _translate():
        batch = client().messages.batches.retrieve(batch_id)
    c = batch.request_counts
    return BatchStatus(batch.processing_status == "ended", c.succeeded + c.errored + c.canceled + c.expired)


def batch_results(batch_id: str, requests: list[Request], usage: Usage, model: str = "") -> list[str | None]:
    """結果を、頼んだ順の文章にする。失敗した・断られた分は None（頼み直すかは呼ぶ側が決める）。

    料金は応答のモデルで計算するので、model（頼んだモデル）は使わない。"""
    texts: list[str | None] = [None] * len(requests)
    with _translate():
        results = list(client().messages.batches.results(batch_id))
    for result in results:
        i = int(result.custom_id[1:])
        if result.result.type != "succeeded":
            print(f"ゆっくり変換: {requests[i].name} は {result.result.type}", file=sys.stderr)
            continue
        message = result.result.message
        _add_usage(usage, message.model, message.usage, BATCH_DISCOUNT)
        if message.stop_reason == "refusal":
            print(f"ゆっくり変換: {requests[i].name} は断られました", file=sys.stderr)
            continue
        texts[i] = "".join(b.text for b in message.content if b.type == "text").strip()
    return texts


def cancel_batch(batch_id: str) -> None:
    with _translate():
        client().messages.batches.cancel(batch_id)
