"""原文の読み上げテキストを、ほかの言語（英語・中国語・利用者が名前で指定した言語）や、やさしい日本語にする。

もとにするのは原文の版の本文（ページの画像や OCR からは作り直さない）。
本文を区切りの行（「3ページ目（全10ページ）」）でページに分け、ページの中身だけを LLM に頼む。
区切りの行は LLM に訳させず、ここで目標の言語の形（「Page 3 of 10」）で作る。
長いページや、区切りのない文書（Excel・HTML）は、空行のところで適当な長さに分けて頼む。
"""

import re
from dataclasses import dataclass

import llm
import pages
import store
from estimate import count_chars, cost_usd
from llm import USD_JPY, Usage
from pipeline import PARALLEL_REQUESTS, OUTPUT_RULES, Progress, run_parallel

STAGE_TRANSLATE = "AI による翻訳"
STAGE_SAVE = "保存"

# 1 回に頼む長さの上限（文字）。これを超えるページは、空行のところで分ける
CHUNK_CHARS = 6000

# 原文の区切りの行の形（原文の言語によって変わる）。番号（n）・ページかスライドか（unit）・全体の数（total）を取り出す
SOURCE_FORMS = [
    (re.compile(r"^(?P<n>\d+)(?P<unit>ページ|枚)目（全(?P<total>\d+)(?:ページ|枚)）$", re.M), {"ページ": "page", "枚": "slide"}),
    (re.compile(r"^(?P<unit>Page|Slide) (?P<n>\d+) of (?P<total>\d+)$", re.M), {"Page": "page", "Slide": "slide"}),
    (
        re.compile(r"^第(?P<n>\d+)(?P<unit>页|张幻灯片)（共(?P<total>\d+)(?:页|张)）$", re.M),
        {"页": "page", "张幻灯片": "slide"},
    ),
]


@dataclass
class Position:
    start: int
    end: int
    number: int
    kind: str  # page / slide
    total: int


def positions(text: str) -> list[Position]:
    """本文の中の区切りの行（どの言語の形でも）を、出てくる順に。"""
    found = [
        Position(m.start(), m.end(), int(m["n"]), kinds[m["unit"]], int(m["total"]))
        for pattern, kinds in SOURCE_FORMS
        for m in pattern.finditer(text)
    ]
    return sorted(found, key=lambda p: p.start)


@dataclass(frozen=True)
class Language:
    code: str  # 版に記録する言語（en・zh-Hans・ja-easy、名前で指定した言語は th などの言語タグ）
    label: str  # 画面に出す名前
    html_lang: str  # 本文に付ける lang 属性
    name: str  # プロンプトの中での言語の名前
    examples: str  # 表・図・紙面のページ番号の訳し方の例
    page: str  # 区切りの行の形（{n} 番号、{total} 全体の数）
    slide: str
    easy: bool = False  # やさしい日本語（翻訳ではなく書き換え）


LANGUAGES: dict[str, Language] = {
    "ja": Language(
        "ja",
        "日本語",
        "ja",
        "日本語",
        "「〜についての表。3行。」「［図：〜］」「紙面のページ番号：38」",
        "{n}ページ目（全{total}ページ）",
        "{n}枚目（全{total}枚）",
    ),
    "en": Language(
        "en",
        "英語",
        "en",
        "英語",
        "「Table about 〜. 3 rows.」「[Figure: 〜]」「Printed page number: 38」",
        "Page {n} of {total}",
        "Slide {n} of {total}",
    ),
    "zh-Hans": Language(
        "zh-Hans",
        "中国語（簡体字）",
        "zh-Hans",
        "中国語（簡体字）",
        "「关于〜的表格。3行。」「［图：〜］」「纸面页码：38」",
        "第{n}页（共{total}页）",
        "第{n}张幻灯片（共{total}张）",
    ),
    "ja-easy": Language(
        "ja-easy",
        "やさしい日本語",
        "ja",
        "やさしい日本語",
        "",
        "{n}ページ目（全部で{total}ページ）",
        "{n}枚目（全部で{total}枚）",
        easy=True,
    ),
}



def custom_language(row: dict) -> Language:
    """利用者が名前で指定した言語（store.languages の行）。区切りの行の形を pages にも教える。"""
    pages.register_form(row["page"], row["slide"])
    return Language(
        row["code"],
        row["label"],
        row["code"],
        f"{row['label']}（言語タグ {row['code']}）",
        f"「[{row['figure']}: 〜]」",
        row["page"],
        row["slide"],
    )


def language_of(code: str) -> Language:
    """翻訳の言語。決まった言語のほかに、名前で指定して保存した言語。どちらでもなければ KeyError。"""
    if code in LANGUAGES:
        return LANGUAGES[code]
    row = store.get_language(code)
    if row is None:
        raise KeyError(code)
    return custom_language(row)


def load_custom_languages() -> None:
    """保存している言語の区切りの行の形を pages に教える（起動したとき）。"""
    for row in store.list_languages():
        custom_language(row)


# 読み上げテキストの作り（翻訳でも保つもの）。原文を作るときの決まり（pipeline.OUTPUT_RULES）と同じ内容
READING_TEXT_RULES = f"""\
読み上げテキストは、次の決まりで作られています。
{OUTPUT_RULES}
- 「紙面のページ番号：38」の行は、紙面に印刷された番号。"""

TRANSLATE_PROMPT = """\
あなたは、視覚障害のある人の情報保障のための翻訳者です。
渡すのは、文書をスクリーンリーダーで聞いて理解できるように作った「読み上げテキスト」の
一部（1 ページ分など）です。これを{name}に翻訳してください。

{rules}
翻訳でも、この作りを保ってください。

翻訳の決まり：
- 原文に書かれていることだけを訳す。説明・注釈・要約・前置き（「以下は翻訳です」など）を足さない。
- 行の数と順番を変えない。行を合わせたり、分けたりしない。
- 箇条書きと番号の記号は、{name}で読み上げやすいものにする。表と図の説明は、上の形を{name}に訳す
  （例：{examples}）。
- 「：」「、」「。」などの記号は、{name}でふつうに使う記号にする（表の行の「項目：値、項目：値」も）。
- 数字・単位・固有名詞は正確に。人名・地名は{name}の一般的な書き方（日本語の人名はヘボン式）。
- 意味が分からないところも推測で補わず、原文に沿って訳す。
- 出力は翻訳した本文だけ。"""

EASY_PROMPT = """\
あなたは、視覚障害のある人の情報保障のための書き手です。
渡すのは、文書をスクリーンリーダーで聞いて理解できるように作った「読み上げテキスト」の
一部（1 ページ分など）です。これを「やさしい日本語」に書き換えてください
（日本語以外で書かれていたら、やさしい日本語に訳してください）。
読み手は、日本語を学んでいる人や、難しい言葉が分かりにくい人です。

{rules}
書き換えでも、この作り（見出し・箇条書き・表・図の説明・紙面のページ番号）を保ってください。

書き換えの決まり：
- 1 つの文を短くする（1 文に 1 つのこと）。「です・ます」で書く。
- 難しい言葉は、やさしい言葉に言い換える。言い換えられない大事な言葉（制度の名前など）は残し、
  あとに（　）で短く説明する。
- 漢語（音読みの熟語）は、なるべくわかりやすい言い方にする
  （例：「確認する」→「たしかめる」、「提出する」→「出す」、「開始」→「はじめ」）。
- 二重否定、受け身、遠回しな言い方を避ける。
- 細かいことや例は、まとめたり省いたりしてよい。ただし、大事なこと（日付、時間、場所、金額、数字、
  するべきこと、してはいけないこと）は省かない。
- 原文にないことを足さない（自分の意見、感想、前置きを書かない）。
- 漢字はそのまま使う（スクリーンリーダーが読むので、ふりがなは付けない）。
- 出力は書き換えた本文だけ。"""


def system_prompt(lang: Language) -> str:
    if lang.easy:
        return EASY_PROMPT.format(rules=READING_TEXT_RULES)
    return TRANSLATE_PROMPT.format(name=lang.name, rules=READING_TEXT_RULES, examples=lang.examples)


def position_line(lang: Language, number: int, total: int, kind: str) -> str:
    """目標の言語の区切りの行。kind は page か slide。"""
    return (lang.slide if kind == "slide" else lang.page).format(n=number, total=total)


def relabel(text: str, lang_code: str) -> str:
    """区切りの行を lang_code の言語の形に書き換える（原文が英語・中国語の文書を保存するとき）。"""
    lang = language_of(lang_code)
    out, last = [], 0
    for p in positions(text):
        out += [text[last : p.start], position_line(lang, p.number, p.total, p.kind)]
        last = p.end
    return "".join(out) + text[last:]


@dataclass
class Part:
    """本文の 1 区切り。label は目標の言語の区切りの行（区切りの前の部分は空）。"""

    label: str
    chunks: list[str]  # LLM に頼む中身（空のページは空の並び）


def split_chunks(body: str, limit: int = CHUNK_CHARS) -> list[str]:
    """空行のところで、limit 文字を超えないように分ける（1 段落が limit を超えるときは、その段落だけで 1 つ）。"""
    body = body.strip()
    if not body:
        return []
    chunks: list[str] = []
    current = ""
    for para in re.split(r"\n\s*\n", body):
        if current and len(current) + len(para) + 2 > limit:
            chunks.append(current)
            current = para
        else:
            current = f"{current}\n\n{para}" if current else para
    if current:
        chunks.append(current)
    return chunks


def split_source(text: str, lang: Language) -> list[Part]:
    """原文の本文を区切りに分け、区切りの行を目標の言語にする。"""
    markers = positions(text)
    parts = [Part("", split_chunks(text[: markers[0].start] if markers else text))]
    for i, m in enumerate(markers):
        end = markers[i + 1].start if i + 1 < len(markers) else len(text)
        label = position_line(lang, m.number, m.total, m.kind)
        parts.append(Part(label, split_chunks(text[m.end : end])))
    return [p for p in parts if p.label or p.chunks]


def clean(text: str) -> str:
    """LLM の返事から、区切りの行に見える行を除く（ページの区切りはここで作るので、混ざると崩れる）。"""
    return pages.position_line().sub("", text).strip()


def to_text(parts: list[Part], texts: list[list[str]]) -> str:
    """区切りと訳をつなぐ。形は pipeline.to_text と同じ（見出しのあとに空行 1 つ、区切りの間に空行 2 つ）。"""
    pieces = []
    for part, chunk_texts in zip(parts, texts):
        body = "\n\n".join(t for t in chunk_texts if t)
        pieces.append(f"{part.label}\n\n{body}" if part.label and body else part.label or body)
    return "\n\n\n".join(p for p in pieces if p) + "\n"


def translate(text: str, lang_code: str, usage: Usage, progress: Progress | None = None) -> str:
    """原文の本文を lang_code の言語にした本文を返す。使用量と料金は usage に足す。"""
    lang = language_of(lang_code)
    progress = progress or Progress()
    parts = split_source(text, lang)
    jobs = [(i, j, chunk) for i, part in enumerate(parts) for j, chunk in enumerate(part.chunks)]
    progress.start(STAGE_TRANSLATE, len(jobs), "区切り")
    system = system_prompt(lang)

    def run(job):
        i, j, chunk = job
        reply = llm.call(system, [{"type": "text", "text": chunk}], f"{lang.code}_{i:04d}_{j}", usage)
        return clean(reply)

    results = run_parallel(run, jobs, progress)
    texts: list[list[str]] = [[""] * len(p.chunks) for p in parts]
    for (i, j, _), result in zip(jobs, results):
        texts[i][j] = result
    return to_text(parts, texts)


# ---------------------------------------------------------------- 見積もり
# トークン数の見込みは、まだ実際の翻訳で測っていない目安。幅を広めに取る

SYSTEM_TOKENS = 700
INPUT_PER_CHAR = 1.0
# 名前で指定した言語は 1.0
OUTPUT_PER_CHAR = {"ja": 1.0, "en": 0.8, "zh-Hans": 0.9, "ja-easy": 1.1}
LOW_FACTOR = 0.6
HIGH_FACTOR = 1.5


def estimate(text: str, lang_code: str) -> dict:
    """翻訳の料金の見積もり（LLM は呼ばない）。モデルごとの幅を返す。"""
    lang = language_of(lang_code)
    parts = split_source(text, lang)
    requests = sum(len(p.chunks) for p in parts)
    chars = count_chars(text)
    writes = min(requests, PARALLEL_REQUESTS)
    tokens = {
        "input_tokens": chars * INPUT_PER_CHAR,
        "output_tokens": chars * OUTPUT_PER_CHAR.get(lang_code, 1.0),
        "cache_write": SYSTEM_TOKENS * writes,
        "cache_read": SYSTEM_TOKENS * (requests - writes),
    }

    def cost_range(price: llm.Price) -> dict:
        usd = cost_usd(**tokens, price=price)
        low, high = usd * LOW_FACTOR, usd * HIGH_FACTOR
        return {
            "usd_low": round(low, 4),
            "usd_high": round(high, 4),
            "jpy_low": round(low * USD_JPY, 1),
            "jpy_high": round(high * USD_JPY, 1),
        }

    return {
        "lang": lang_code,
        "chars": chars,
        "requests": requests,
        **cost_range(llm.default_model().price),
        "usd_jpy_rate": USD_JPY,
        "by_model": {m.id: cost_range(m.price) for m in llm.selectable_models() + llm.dev_models()},
    }
