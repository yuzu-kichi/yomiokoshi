"""llm を単独で動かす。モデルどうしで、同じページの結果を見比べるときなどに使う。

    python -m llm --list
    python -m llm --check-key
    python -m llm --system 指示.txt --image page.png "このページを読み上げ用の文章にしてください"
    python -m llm --model claude-sonnet-5-6 --system "短く答えてください" "こんにちは"

応答は標準出力に、使ったトークンと料金は標準エラーに出す。
"""

import argparse
import base64
import json
import sys
from pathlib import Path

from . import Usage, call, check_key, default_model, models
from .registry import PROVIDERS

MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


def _text_or_file(value: str) -> str:
    path = Path(value)
    return path.read_text(encoding="utf-8") if path.is_file() else value


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m llm", description="LLM を 1 回呼ぶ。")
    parser.add_argument("prompt", nargs="?", help="頼む文（ファイルの名前でもよい）")
    parser.add_argument("--model", help=f"models.yaml の id（省略すると {default_model().id}）")
    parser.add_argument("--system", default="", help="指示文（ファイルの名前でもよい）")
    parser.add_argument("--image", action="append", default=[], type=Path, help="画像（何度でも付けられる）")
    parser.add_argument("--list", action="store_true", help="登録されているモデルを出す")
    parser.add_argument("--check-key", action="store_true", help="API キーが使えるかを確かめる（料金はかからない）")
    args = parser.parse_args()

    if args.list:
        for m in models():
            p = m.price
            print(
                f"{m.id}\t{m.provider}\t{m.label}{'（隠す）' if m.hidden else ''}\t"
                f"入力 ${p.input} / 出力 ${p.output} / キャッシュ読込 ${p.cache_read} / 書込 ${p.cache_write}（100 万トークンあたり）"
            )
        return
    if args.check_key:
        for provider in sorted({m.provider for m in models()} & set(PROVIDERS)):
            print(f"{provider}\t{check_key(provider)}")
        return
    if not args.prompt and not args.image:
        parser.error("頼む文か画像を渡してください")

    content: list[dict] = []
    for image in args.image:
        media_type = MEDIA_TYPES.get(image.suffix.lower())
        if media_type is None:
            parser.error(f"{image.name}: 画像は {', '.join(MEDIA_TYPES)} のどれかです")
        data = base64.b64encode(image.read_bytes()).decode()
        content.append({"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}})
    if args.prompt:
        content.append({"type": "text", "text": _text_or_file(args.prompt)})

    usage = Usage()
    print(call(_text_or_file(args.system), content, "python -m llm", usage, model=args.model))
    print(json.dumps(usage.to_dict(), ensure_ascii=False), file=sys.stderr)


if __name__ == "__main__":
    main()
