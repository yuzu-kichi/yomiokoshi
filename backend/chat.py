"""変換したテキストを、利用者の指示に従って修正・説明する対話機能。

記憶の管理は単純にしている:
- サーバーは状態を持たない。毎回、現在のテキストと直近の会話をクライアントから受け取る。
- 送られてきた会話のうち、直近 MAX_HISTORY_TURNS 往復だけを使い、長い発言は切り詰める。
  テキスト自体は常に最新版が送られてくるので、古い会話を捨てても内容は失われない。
- Claude にはテキスト全体を書き直させず、「置き換え前 → 置き換え後」の編集だけを返させる。
  出力が短くて安く、触っていない部分（ページの区切りなど）が勝手に変わらない。
"""

import json
from dataclasses import dataclass

from pipeline import OUTPUT_RULES
import llm
from llm import Usage

MAX_HISTORY_TURNS = 3
MAX_MESSAGE_CHARS = 1000
MAX_INSTRUCTION_CHARS = 2000  # 指示の長さの上限（api.ChatRequest と同じ）

CHAT_SYSTEM_PROMPT = f"""\
あなたは視覚障害者のための情報保障を担当しています。
印刷物や資料を読み上げ用に変換したテキストについて、利用者と対話します。
利用者はスクリーンリーダーで、テキストと、あなたの返事を音声で聞いています。

できること:
- テキストの修正（誤字の修正、言い換え、要約の追加、説明の補足、不要な部分の削除など）
- テキストの内容についての質問への回答

修正のしかた:
- テキスト全体を書き直さず、変更する箇所ごとに edits に「old（今のテキストの一部を
  そのまま抜き出したもの）」と「new（置き換え後）」を入れる。
- old はテキスト中に 1 回だけ現れる長さにする（前後の文を含めて一意にする）。
  空白・改行・記号も含めて正確に写す。
- 文を追加するときは、追加したい位置の直前の文を old にし、new にその文と追加分を書く。
- 修正するのは、新しい指示で頼まれたところだけ。テキストは利用者が選んだ版で、直近の
  やりとりで行った修正が入っていないことがあるが、それは利用者の選択なので、
  頼まれない限り過去の修正をやり直さない。
- 「3枚目（全6枚）」「2ページ目（全10ページ）」のような区切りの行は、利用者が
  明示的に頼まない限り変えない（翻訳したテキストでは「Slide 3 of 6」「第2页（共10页）」などの形）。
- テキストが翻訳（英語・中国語など）や、やさしい日本語のときは、修正もその言語・その書き方で書く。
- 修正後のテキストも、以下の書き方を守る。

{OUTPUT_RULES}
返事（reply）について:
- 何をしたか、または質問への答えを、音声で聞いて分かる短い文で書く。
  例：「3枚目の表を、行ごとの文章に直しました。」
- 修正しない場合（質問への回答など）は edits を空にする。
- 元の資料の画像は手元にないので、画像を見ないと分からないことを聞かれたら、そう伝える。
"""

EDIT_SCHEMA = {
    "type": "json_schema",
    "schema": {
        "type": "object",
        "properties": {
            "reply": {"type": "string"},
            "edits": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"old": {"type": "string"}, "new": {"type": "string"}},
                    "required": ["old", "new"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["reply", "edits"],
        "additionalProperties": False,
    },
}


@dataclass
class ChatResult:
    reply: str
    document: str
    applied: int
    failed: list[str]


def trim_history(history: list[dict]) -> list[dict]:
    """直近の数往復だけを残し、長い発言は切り詰める。"""
    recent = history[-MAX_HISTORY_TURNS * 2 :]
    trimmed = []
    for m in recent:
        content = m["content"]
        if len(content) > MAX_MESSAGE_CHARS:
            content = content[:MAX_MESSAGE_CHARS] + "…（以下省略）"
        trimmed.append({"role": m["role"], "content": content})
    return trimmed


def apply_edits(document: str, edits: list[dict]) -> tuple[str, int, list[str]]:
    """編集を順に当てる。old が見つからない・複数ある編集は当てずに返す。"""
    applied, failed = 0, []
    for edit in edits:
        old, new = edit["old"], edit["new"]
        count = document.count(old) if old else 0
        if count == 1:
            document = document.replace(old, new, 1)
            applied += 1
        else:
            failed.append(old[:40])
    return document, applied, failed


def chat(document: str, history: list[dict], instruction: str, usage: Usage) -> ChatResult:
    recent = trim_history(history)
    transcript = "\n".join(
        f"{'利用者' if m['role'] == 'user' else 'あなた'}：{m['content']}" for m in recent
    )
    content = [
        # テキストを先頭に置いてキャッシュする。質問だけが続くあいだは安く済む
        # （修正するとテキストが変わるので、次の回はキャッシュが効かない）。
        {
            "type": "text",
            "text": f"現在のテキスト:\n<document>\n{document}\n</document>",
            "cache_control": {"type": "ephemeral"},
        },
        {
            "type": "text",
            "text": (f"直近のやりとり:\n{transcript}\n\n" if transcript else "")
            + f"利用者の新しい指示：{instruction}",
        },
    ]
    raw = llm.call(CHAT_SYSTEM_PROMPT, content, "チャット", usage, output_format=EDIT_SCHEMA)
    data = json.loads(raw)
    new_document, applied, failed = apply_edits(document, data["edits"])
    reply = data["reply"]
    if failed:
        reply += f"（ただし {len(failed)} か所は、修正する場所を特定できず反映していません。）"
    return ChatResult(reply=reply, document=new_document, applied=applied, failed=failed)


# ---------------------------------------------------------------- 見積もり（LLM は呼ばない）
# 入力は 1 字 1 トークンとみなす（estimate.TEXT_INPUT_PER_CHAR と同じ。英語の本文では多めに出る）。
# いちばん安い場合：テキストがキャッシュから読まれ、返事が短い。
# いちばん高い場合：テキストをキャッシュに書き込み、出力がその会社の上限（llm.max_output_tokens）まで出る。
# 1 回の呼び出しなので、実際の料金がいちばん高い場合を超えることはない。

SHORT_REPLY_TOKENS = 300


def estimate(document: str, history: list[dict], model: llm.Model) -> dict:
    recent = trim_history(history)
    text_tokens = len(CHAT_SYSTEM_PROMPT) + len(document) + 30
    rest_tokens = sum(len(m["content"]) for m in recent) + MAX_INSTRUCTION_CHARS + 30
    price = model.price
    low = (text_tokens * price.cache_read + rest_tokens * price.input + SHORT_REPLY_TOKENS * price.output) / 1_000_000
    high = (
        text_tokens * max(price.cache_write, price.input)
        + rest_tokens * price.input
        + llm.max_output_tokens(model.provider) * price.output
    ) / 1_000_000
    return {
        "model": model.id,
        "usd_low": round(low, 4),
        "usd_high": round(high, 4),
        "jpy_low": round(low * llm.USD_JPY, 1),
        "jpy_high": round(high * llm.USD_JPY, 1),
    }
