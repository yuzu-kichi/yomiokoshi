"""変換する前の費用の見積もり。Claude は呼ばないので、見積もり自体に料金はかからない。

費用は「Claude に渡す量（入力）」と「Claude が書く量（出力）」で決まる。
- 入力：ほぼページ数で決まる（ページの画像・OCR の結果・埋め込みテキスト・指示文）。
- 出力：出来上がる本文の文字数でほぼ決まる。変換前に分かる文字数（PDF などに埋め込まれた文字、
  なければ OCR で読んだ文字）を、その目安にする。

係数は実際の変換の記録から決めた（docs/method.html「費用の見積もり」）。
"""

from pathlib import Path

import pypdfium2

import llm
from llm import USD_JPY
from pipeline import (
    EXCEL_SUFFIXES,
    HTML_SUFFIXES,
    IMAGE_SUFFIXES,
    OFFICE_SUFFIXES,
    PARALLEL_REQUESTS,
    PDFIUM_LOCK,
    STAGE_EXTRACT,
    STAGE_OFFICE,
    Prepared,
    Progress,
    excel_chunks,
    html_chunks,
)

# ---- ページごとに画像にして読む形式（記録：6 枚 / 16 ページ / 21 枚の 3 件から）
# 指示文（system）。キャッシュされるので、最初の数回だけ書き込み、あとは読み込みの料金になる
VISUAL_SYSTEM_TOKENS = 850
# 指示文以外の入力：画像などページごとにほぼ一定の分と、ページの文字数に比例する分（OCR の結果と埋め込みテキスト）
VISUAL_INPUT_BASE_PER_PAGE = 3300
VISUAL_INPUT_PER_CHAR = 1.6
# 出力：本文の文字数とほぼ同じトークン数。図の説明などの分をページごとに少し足す
OUTPUT_PER_CHAR = 0.95
OUTPUT_BASE_PER_PAGE = 40

# ---- 文字として渡す形式（Excel・HTML）。記録がまだ少ないので幅を広めにとる
TEXT_SYSTEM_TOKENS = 550
TEXT_INPUT_PER_CHAR = 1.0
TEXT_OUTPUT_PER_CHAR = 0.6

# 埋め込みの文字がこれより少ないページは、スキャンしたページとみなして OCR で数える
SCANNED_PAGE_CHARS = 30
# OCR で数えるページの数（全部読むと 1 ページ 5 秒ほどかかるので、何ページか選んで全体に広げる）
OCR_SAMPLE_PAGES = 3

STAGE_COUNT = "埋め込まれた文字の集計"
STAGE_SAMPLE_OCR = "文字のないページの読み取り（OCR）"
STAGE_CALC = "費用の計算"

# 見積もりの幅（係数のばらつきと、図の説明の増減を見込む）
LOW_FACTOR = 0.8
HIGH_FACTOR = 1.3


def count_chars(text: str) -> int:
    """空白と改行を除いた文字数。"""
    return sum(1 for c in text if not c.isspace())


def ocr_chars(prep: Prepared, images: list[Path], progress: Progress) -> list[int]:
    # 読んだ結果は prep に残るので、変換のときにこのページは OCR をかけ直さない
    progress.start(STAGE_SAMPLE_OCR, len(images), "ページ")
    ocr = prep.ocr(images, progress)
    return [sum(count_chars(line.get("text", "")) for line in ocr[img.name]) for img in images]


def cost_usd(
    input_tokens: float, output_tokens: float, cache_write: float = 0, cache_read: float = 0, price: llm.Price | None = None
) -> float:
    """トークン数の見込みを料金にする。price を省くと既定のモデルの料金。"""
    price = price or llm.default_model().price
    return (
        input_tokens * price.input
        + output_tokens * price.output
        + cache_write * price.cache_write
        + cache_read * price.cache_read
    ) / 1_000_000


def visual_estimate(prep: Prepared, progress: Progress) -> dict:
    suffix = prep.suffix
    if suffix in IMAGE_SUFFIXES:
        progress.plan([STAGE_SAMPLE_OCR, STAGE_CALC])
        page_chars = ocr_chars(prep, [prep.input], progress)
        return {"pages": 1, "chars": page_chars[0], "chars_source": "ocr", "ocr_sampled": 1}

    # OCR は文字のないページがあったときだけ。先に予定として出しておく
    progress.plan(([STAGE_OFFICE] if suffix in OFFICE_SUFFIXES else []) + [STAGE_COUNT, STAGE_CALC])
    if suffix in OFFICE_SUFFIXES:
        progress.start(STAGE_OFFICE)
    # PDF は prep に残る（サムネイルと同時に頼まれても、LibreOffice は 1 回だけ動く）
    pdf_path = str(prep.pdf())
    # 非表示のスライドは PDF にならず、変換でも Claude に渡さないので、PDF のページ数で数える
    embedded = []
    with PDFIUM_LOCK:  # PDFium はスレッドに対応していない（pipeline.PDFIUM_LOCK）
        pdf = pypdfium2.PdfDocument(pdf_path)
        try:
            page_count = len(pdf)
            progress.start(STAGE_COUNT, page_count, "ページ")
            for page in pdf:
                embedded.append(count_chars(page.get_textpage().get_text_bounded()))
                progress.advance()
        finally:
            pdf.close()
    scanned = [i for i, n in enumerate(embedded) if n < SCANNED_PAGE_CHARS]
    if not scanned:
        return {"pages": page_count, "chars": sum(embedded), "chars_source": "embedded", "ocr_sampled": 0}

    # スキャンしたページから等間隔に選んで OCR し、1 ページの平均を残りのスキャンページにも当てはめる
    stages = progress.snapshot()["stages"]
    progress.plan(stages[:-1] + [STAGE_SAMPLE_OCR, STAGE_CALC])
    progress.start(STAGE_COUNT, page_count, "ページ")
    progress.set_done(page_count)
    step = max(1, len(scanned) // OCR_SAMPLE_PAGES)
    sample = scanned[::step][:OCR_SAMPLE_PAGES]
    images = [p.path for p in prep.page_images([i + 1 for i in sample])]
    counts = ocr_chars(prep, images, progress)
    average = sum(counts) / len(counts)
    chars = sum(n for i, n in enumerate(embedded) if i not in scanned) + round(average * len(scanned))
    source = "ocr" if len(scanned) == page_count else "mixed"
    return {"pages": page_count, "chars": chars, "chars_source": source, "ocr_sampled": len(sample)}


def estimate(prep: Prepared, progress: Progress | None = None) -> dict:
    """見積もり。料金は幅（low〜high）で返す。progress に進み具合を書く。"""
    progress = progress or Progress()
    suffix = prep.suffix
    path = prep.input
    if suffix in EXCEL_SUFFIXES or suffix in HTML_SUFFIXES:
        progress.plan([STAGE_EXTRACT, STAGE_CALC])
        progress.start(STAGE_EXTRACT)
        texts = [c[1] for c in excel_chunks(path)] if suffix in EXCEL_SUFFIXES else html_chunks(path)
        chars = sum(len(t) for t in texts)
        requests = len(texts)
        tokens = {
            "input_tokens": chars * TEXT_INPUT_PER_CHAR + TEXT_SYSTEM_TOKENS * requests,
            "output_tokens": chars * TEXT_OUTPUT_PER_CHAR,
        }
        info = {"pages": None, "chars": chars, "chars_source": "text", "ocr_sampled": 0, "requests": requests}
        low_factor, high_factor = 0.5, 1.5
    else:
        info = visual_estimate(prep, progress)
        progress.start(STAGE_CALC)
        pages, chars = info["pages"], info["chars"]
        info["requests"] = pages
        # 同時に送る最初の数回は指示文のキャッシュがまだないので書き込み、それ以降は読み込み
        writes = min(pages, PARALLEL_REQUESTS)
        tokens = {
            "input_tokens": VISUAL_INPUT_BASE_PER_PAGE * pages + VISUAL_INPUT_PER_CHAR * chars,
            "output_tokens": OUTPUT_PER_CHAR * chars + OUTPUT_BASE_PER_PAGE * pages,
            "cache_write": VISUAL_SYSTEM_TOKENS * writes,
            "cache_read": VISUAL_SYSTEM_TOKENS * (pages - writes),
        }
        low_factor, high_factor = LOW_FACTOR, HIGH_FACTOR

    def cost_range(model: llm.Model) -> dict:
        usd = cost_usd(**tokens, price=model.price) + lang_detect_usd(model)
        low, high = usd * low_factor, usd * high_factor
        return {
            "usd_low": round(low, 4),
            "usd_high": round(high, 4),
            "jpy_low": round(low * USD_JPY, 1),
            "jpy_high": round(high * USD_JPY, 1),
        }

    # トークン数の見込みは Claude で測った値。ほかの会社のモデルは、同じ量として料金だけ替えた目安
    return {
        **info,
        **cost_range(llm.default_model()),
        "usd_jpy_rate": USD_JPY,
        "by_model": {m.id: cost_range(m) for m in llm.selectable_models() + llm.dev_models()},
    }


# 原文の言語の判定（変換のあとに 1 回、同じ会社の軽いモデルで）。冒頭 2,000 字と指示文、短い答え（考えた分を含む）
LANG_DETECT_INPUT_TOKENS = 2600
LANG_DETECT_OUTPUT_TOKENS = 200


def lang_detect_usd(model: llm.Model) -> float:
    light = llm.light_model(model.provider) or model
    return cost_usd(LANG_DETECT_INPUT_TOKENS, LANG_DETECT_OUTPUT_TOKENS, price=light.price)
