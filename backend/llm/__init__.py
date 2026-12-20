"""LLM を呼ぶためだけのモジュール。アプリのほかの部分（store・pipeline・api）は読み込まない。

使うモデルは backend/models.yaml に書く（いちばん上のモデルが既定）。アプリからは、ここに並べた名前だけを使う。

    import llm
    usage = llm.Usage()
    text = llm.call("指示文", [{"type": "text", "text": "…"}], "名前", usage)

単独でも動かせる：python -m llm --help
"""


from . import anthropic_api, gemini_api, keys, openai_api
from .registry import Model, ModelsFileError, Price, default_model, find, models, price
from .types import (
    USD_JPY,
    CreditError,
    KeyRejectedError,
    LLMError,
    MissingKeyError,
    RateLimitError,
    Request,
    UnavailableError,
    Usage,
)


__all__ = [
    "USD_JPY",
    "BatchStatus",
    "CreditError",
    "KeyRejectedError",
    "LLMError",
    "MissingKeyError",
    "Model",
    "ModelsFileError",
    "Price",
    "RateLimitError",
    "Request",
    "UnavailableError",
    "Usage",
    "batch_results",
    "batch_status",
    "call",
    "cancel_batch",
    "check_key",
    "default_model",
    "find",
    "selectable_models",
    "key_statuses",
    "keys_editable",
    "models",
    "price",
    "save_key",
    "submit_batch",
]

BatchStatus = anthropic_api.BatchStatus
_PROVIDERS = {"anthropic": anthropic_api, "openai": openai_api, "gemini": gemini_api}
# API キーを確かめる会社と、画面に出す名前
_KEY_CHECKERS = {"anthropic": anthropic_api, "openai": openai_api, "gemini": gemini_api}
PROVIDER_LABELS = {"anthropic": "Anthropic", "openai": "OpenAI", "gemini": "Google"}


def selectable_models() -> list[Model]:
    """画面で選べるモデル（enabled で、hidden でないもの）。いちばん上が既定。"""
    return [m for m in models() if m.enabled and not m.hidden]


def _model(model_id: str | None) -> Model:
    if model_id is None:
        return default_model()
    found = find(model_id)
    if found is None:
        raise LLMError(f"{model_id} は models.yaml に登録されていません。")
    if not found.enabled:
        raise LLMError(f"{found.label} は models.yaml で使わない設定（enabled: false）になっています。")
    return found


def _provider(model: Model):
    return _PROVIDERS[model.provider]


def call(
    system: str,
    content: list[dict],
    name: str,
    usage: Usage,
    output_format: dict | None = None,
    model: str | None = None,
) -> str:
    """LLM を 1 回呼び、応答のテキストを返す。使用量は usage に足す。

    output_format は {"type": "json_schema", "schema": {...}}。渡すと、その形の JSON の文字列が返る。
    model を省くと usage.model で呼ぶ。
    """
    m = _model(model or usage.model)
    return _provider(m).call(m.id, system, content, name, usage, output_format)


def check_key(provider: str = "anthropic") -> str:
    """その会社の API キーが使えるか：ok / missing / invalid / unknown（料金はかからない）。"""
    return _KEY_CHECKERS[provider].check_key()


def key_statuses() -> list[dict]:
    """会社ごとの API キーの状態。in_use は、既定のモデルがその会社のものか（そのキーがないと変換できない）。"""
    in_use = default_model().provider
    return [
        {"provider": p, "label": label, "status": check_key(p), "in_use": p == in_use, "hint": keys.hint(p)}
        for p, label in PROVIDER_LABELS.items()
    ]


def keys_editable() -> bool:
    """画面から API キーを変えてよいか（この PC の中からしか開けないときだけ）"""
    return keys.editable()


def save_key(provider: str, key: str) -> str:
    """API キーを確かめて保存する。答えは ok / invalid / unknown（invalid なら保存しない）。
    キーの形がおかしければ ValueError"""

    def reset():
        anthropic_api._client = None  # 古いキーを覚えたクライアントを作り直させる

    return keys.save(provider, key, lambda: check_key(provider), reset)


# ---------------------------------------------------------------- ゆっくり変換（Batch、半額）
# Batch の番号は会社ごとに違うので、呼ぶ側は送ったときのモデルを覚えておき、同じモデルを渡す。


def submit_batch(requests: list[Request], model: str | None = None) -> str:
    m = _model(model)
    if not m.batch:
        raise LLMError(f"{m.label} ではゆっくり変換は使えません。通常の変換を選んでください。")
    return _provider(m).submit_batch(m.id, requests)


def _sent_model(model: str | None) -> Model:
    """送ったあとの Batch のモデル。送ったあとで enabled: false にしても、確かめ・受け取り・取り消しはできるようにする。"""
    if model is None:
        return default_model()
    found = find(model)
    if found is None:
        raise LLMError(f"{model} は models.yaml に登録されていません。")
    return found


def batch_status(batch_id: str, model: str | None = None) -> BatchStatus:
    return _provider(_sent_model(model)).batch_status(batch_id)


def batch_results(batch_id: str, requests: list[Request], usage: Usage, model: str | None = None) -> list[str | None]:
    """頼んだ順の文章。失敗した・断られた分は None。"""
    m = _sent_model(model)
    return _provider(m).batch_results(batch_id, requests, usage, m.id)


def cancel_batch(batch_id: str, model: str | None = None) -> None:
    _provider(_sent_model(model)).cancel_batch(batch_id)


