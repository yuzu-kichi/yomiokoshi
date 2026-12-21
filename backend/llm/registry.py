"""models.yaml を読んで、モデルの一覧と料金を返す。書き方がおかしければ、読み込んだ時点でエラーにする。"""

import os
from dataclasses import dataclass
from pathlib import Path

import yaml

PROVIDERS = ("anthropic", "openai", "gemini", "fake")
# 偽の LLM（開発用。お金はかからない）。画面のアドレスに ?fake=1 を付けたときだけ選べ、既定のモデルにはならない
FAKE = "fake"


def _models_file() -> Path:
    """models.yaml の場所：backend/models.yaml（コンテナの中では /app/models.yaml）。

    YOMIOKOSHI_MODELS_FILE で別のファイルを指定することもできる。
    """
    if env := os.environ.get("YOMIOKOSHI_MODELS_FILE"):
        return Path(env)
    return Path(__file__).resolve().parent.parent / "models.yaml"


MODELS_FILE = _models_file()


@dataclass(frozen=True)
class Price:
    """100 万トークンあたりの米ドル。"""

    input: float
    output: float
    cache_read: float
    cache_write: float


@dataclass(frozen=True)
class Model:
    id: str
    provider: str
    label: str
    price: Price
    hidden: bool = False
    enabled: bool = True
    batch: bool = True  # ゆっくり変換（Batch、半額）が使えるか
    light: bool = False  # 軽い用途（原文の言語の判定など）に使う、その会社の安いモデルか
    fake: "FakeSettings | None" = None  # 偽の LLM の動き（provider が fake のときだけ）
    speech: bool = False  # 音声ファイルを作るモデル（読み上げテキストを声にする）。変換・翻訳・チャットの選択肢には出さない

    @property
    def dev(self) -> bool:
        """偽の LLM（開発用）か。"""
        return self.provider == FAKE


@dataclass(frozen=True)
class FakeSettings:
    """偽の LLM の動き（models.yaml の fake: の下）。"""

    delay: float = 1.0  # 1 回の呼び出しで待つ秒数
    ocr: bool = False  # 変換で本物の OCR を通すか（false なら飛ばす）
    costly_from: int = 0  # このページ（ページでないものは、この回の呼び出し）から、使ったことにする量を costly_scale 倍にする（0 ならしない）
    costly_scale: float = 1.0


class ModelsFileError(ValueError):
    pass


def _number(path: Path, where: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ModelsFileError(f"{path.name}: {where} は 0 以上の数で書いてください（いま：{value!r}）")
    return float(value)


def load(path: Path = MODELS_FILE) -> list[Model]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    entries = data.get("models") if isinstance(data, dict) else None
    if not entries or not isinstance(entries, list):
        raise ModelsFileError(f"{path.name}: models: の下に、モデルを 1 つ以上書いてください")
    models: list[Model] = []
    for n, e in enumerate(entries, 1):
        if not isinstance(e, dict):
            raise ModelsFileError(f"{path.name}: {n} 番目のモデルの書き方が正しくありません")
        for key in ("id", "provider", "label", "usd_per_1m_tokens"):
            if not e.get(key):
                raise ModelsFileError(f"{path.name}: {n} 番目のモデルに {key} がありません")
        if e["provider"] not in PROVIDERS:
            raise ModelsFileError(f"{path.name}: {e['id']} の provider は {' / '.join(PROVIDERS)} のどれかです")
        p = e["usd_per_1m_tokens"]
        if not isinstance(p, dict) or "input" not in p or "output" not in p:
            raise ModelsFileError(f"{path.name}: {e['id']} の usd_per_1m_tokens に input と output を書いてください")
        unknown = set(p) - {"input", "output", "cache_read", "cache_write"}
        if unknown:
            raise ModelsFileError(f"{path.name}: {e['id']} の usd_per_1m_tokens に知らない項目があります：{', '.join(sorted(unknown))}")
        where = f"{e['id']} の usd_per_1m_tokens"
        price_in = _number(path, f"{where}.input", p["input"])
        price = Price(
            input=price_in,
            output=_number(path, f"{where}.output", p["output"]),
            cache_read=_number(path, f"{where}.cache_read", p.get("cache_read", price_in)),
            cache_write=_number(path, f"{where}.cache_write", p.get("cache_write", price_in)),
        )
        for flag in ("hidden", "enabled", "batch", "light", "speech"):
            if flag in e and not isinstance(e[flag], bool):
                raise ModelsFileError(f"{path.name}: {e['id']} の {flag} は true か false で書いてください")
        fake = _fake_settings(path, e) if e["provider"] == FAKE else None
        models.append(
            Model(
                str(e["id"]),
                e["provider"],
                str(e["label"]),
                price,
                e.get("hidden", False),
                e.get("enabled", True),
                e.get("batch", True),
                e.get("light", False),
                fake,
                e.get("speech", False),
            )
        )
    ids = [m.id for m in models]
    if dup := sorted({i for i in ids if ids.count(i) > 1}):
        raise ModelsFileError(f"{path.name}: 同じ id が 2 回あります：{', '.join(dup)}")
    if not any(m.enabled and not m.hidden and not m.dev and not m.speech for m in models):
        raise ModelsFileError(f"{path.name}: 使えるモデル（enabled で、hidden でないもの）が 1 つもありません")
    return models


def _fake_settings(path: Path, e: dict) -> FakeSettings:
    f = e.get("fake") or {}
    if not isinstance(f, dict) or set(f) - {"delay", "ocr", "costly_from", "costly_scale"}:
        raise ModelsFileError(f"{path.name}: {e['id']} の fake: には delay・ocr・costly_from・costly_scale だけを書けます")
    if "ocr" in f and not isinstance(f["ocr"], bool):
        raise ModelsFileError(f"{path.name}: {e['id']} の fake.ocr は true か false で書いてください")
    where = f"{e['id']} の fake"
    return FakeSettings(
        delay=_number(path, f"{where}.delay", f.get("delay", 1.0)),
        ocr=f.get("ocr", False),
        costly_from=int(_number(path, f"{where}.costly_from", f.get("costly_from", 0))),
        costly_scale=_number(path, f"{where}.costly_scale", f.get("costly_scale", 1.0)),
    )


_models: list[Model] | None = None


def models() -> list[Model]:
    """登録されているモデル（はじめて呼んだときに models.yaml を読む）。"""
    global _models
    if _models is None:
        _models = load()
    return _models


def default_model() -> Model:
    """既定のモデル：使えるもの（enabled で、hidden でないもの）のうち、いちばん上。"""
    return next(m for m in models() if m.enabled and not m.hidden and not m.dev and not m.speech)


def light_model(provider: str) -> Model | None:
    """その会社の軽い用途のモデル（light: true で enabled のもののうち、いちばん上）。なければ None。"""
    return next((m for m in models() if m.light and m.enabled and not m.speech and m.provider == provider), None)


def find(model_id: str) -> Model | None:
    return next((m for m in models() if m.id == model_id), None)


def price(model_id: str) -> Price:
    """そのモデルの料金。表にないモデル（思わぬモデルが応答したとき）は、既定のモデルの料金で概算する。"""
    found = find(model_id)
    return (found or default_model()).price
