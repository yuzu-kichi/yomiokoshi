"""どの会社の API で呼んでも同じ形で扱う、頼みごと・使用量・エラー。

頼みごとの中身（content）は、次の形の部品の並び：
  {"type": "text", "text": "…"}
  {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "<base64>"}}
文字の部品に "cache_control": {"type": "ephemeral"} を付けると、そこまでをキャッシュしてよい印になる
（キャッシュのしくみがない、または自動の会社では無視する）。
Anthropic の形と同じなので Claude にはそのまま渡し、ほかの会社には、それぞれの呼び出しの中で直す。
"""

import os
import threading
from dataclasses import dataclass, field

from . import registry

# 円の目安を出すための換算レート（環境変数で変更できる）
USD_JPY = float(os.environ.get("USD_JPY", "150"))


@dataclass
class Request:
    """LLM への 1 回分の頼みごと。"""

    name: str  # ログ用（page_0003.png、シート名など）
    system: str
    content: list[dict]


@dataclass
class Usage:
    """複数回の呼び出しをまたいで、トークン数と料金を足し上げる。スレッドから同時に足してよい。"""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    usd: float = 0.0
    requests: int = 0
    # 頼むモデル（models.yaml の id）。料金は、実際に応答したモデルで計算する
    model: str = field(default_factory=lambda: registry.default_model().id)
    batch: bool = False  # ゆっくり変換（Batch API、半額）で払ったか
    # 利用者が承知した料金の上限（米ドル）。超えたら次の呼び出しをせずに BudgetError（llm.call が確かめる）。
    # 同時に頼んでいる分（最大 PARALLEL_REQUESTS）は止められないので、その分だけ超えることがある
    limit_usd: float | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(
        self, model: str, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0, discount: float = 1.0
    ) -> None:
        """実際に応答したモデルの料金で足す。discount は料金の倍率（ゆっくり変換は 0.5）。"""
        price = registry.price(model)
        usd = (
            input_tokens * price.input
            + output_tokens * price.output
            + cache_read * price.cache_read
            + cache_write * price.cache_write
        ) / 1_000_000 * discount
        with self._lock:
            self.input_tokens += input_tokens
            self.output_tokens += output_tokens
            self.cache_read_tokens += cache_read
            self.cache_write_tokens += cache_write
            self.usd += usd
            self.requests += 1

    def absorb(self, d: dict) -> None:
        """別に数えた使用量（to_dict の形）を足す。ページごとに残した使用量を、変換全体にまとめるときに使う。"""
        with self._lock:
            self.input_tokens += d["input_tokens"]
            self.output_tokens += d["output_tokens"]
            self.cache_read_tokens += d["cache_read_tokens"]
            self.cache_write_tokens += d["cache_write_tokens"]
            self.usd += d["usd"]
            self.requests += d["requests"]

    def to_dict(self) -> dict:
        return {
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "requests": self.requests,
            "usd": round(self.usd, 6),
            "jpy": round(self.usd * USD_JPY, 2),
            "usd_jpy_rate": USD_JPY,
            "batch": self.batch,
        }


# ---------------------------------------------------------------- エラー
# 会社ごとの API のエラーは、呼び出しの中でこれに直す。文はそのまま画面に出せる。


class LLMError(RuntimeError):
    """LLM の呼び出しの失敗。"""


class MissingKeyError(LLMError):
    """API キーが設定されていない。"""

    def __init__(self, env: str = "ANTHROPIC_API_KEY") -> None:
        if env == "ANTHROPIC_API_KEY":
            super().__init__(
                "API キーが設定されていません。"
                "よみおこしのフォルダで bash install.sh --key を実行して、キーを入れてください"
                "（開発用に動かしているときは、.env に ANTHROPIC_API_KEY を書いて docker compose up -d を実行）。"
            )
        else:
            super().__init__(
                f"このモデルの会社の API キー（{env}）が設定されていません。"
                f".env に {env} を書いて docker compose up -d を実行するか、別のモデルを選んでください。"
            )


class KeyRejectedError(LLMError):
    """API キーが通らない（正しくない・消された）。"""


class CreditError(LLMError):
    """クレジットの残高が足りない。"""


class RateLimitError(LLMError):
    """利用回数の上限に達した。"""


class UnavailableError(LLMError):
    """混み合っている・一時的に使えない。"""


class BudgetError(LLMError):
    """利用者が承知した料金の上限（Usage.limit_usd）を超えたので、次の呼び出しをしなかった。"""
