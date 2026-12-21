"""文書ファイルを、スクリーンリーダーで読み上げやすいプレーンテキストに変換するパイプライン。

対応形式と処理の流れ:
- PDF / 画像 (PNG, JPEG) / Word (DOCX) / PowerPoint (PPTX)
    見た目のレイアウトが重要なので「ページ画像 + OCR → Claude」で再構成する。
    Word / PowerPoint は LibreOffice で PDF にしてから同じ処理に通す。
- Excel (XLSX) / HTML
    構造（セル位置・タグ）がそのまま情報なので、画像化せずに構造を Claude に渡す。

使い方:
    uv run python pipeline.py <ファイル> [--out 出力ディレクトリ]
"""

import argparse
import base64
import ctypes
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import openpyxl
import pypdfium2
import pypdfium2.raw as pdfium_c
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from bs4 import BeautifulSoup, Comment
from PIL import Image

import llm
from llm import Request, Usage

PDF_DPI = 200

# PDFium（pypdfium2）はスレッドに対応していない。見積もり・サムネイル・変換が別のスレッドで
# 同時に PDF を開くと、メモリが壊れてサーバーごと落ちる（malloc(): unaligned tcache chunk detected）。
# PDF を開く・描く・閉じるは、すべてこの鍵を持って行う。閉じ忘れると、GC が鍵なしで閉じてしまうので必ず閉じる。
PDFIUM_LOCK = threading.Lock()
MAX_IMAGE_EDGE = 2000  # Claude に渡す画像の長辺（px）
PARALLEL_REQUESTS = 4
EXCEL_ROWS_PER_CHUNK = 300
HTML_CHARS_PER_CHUNK = 40_000

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
OFFICE_SUFFIXES = {".docx", ".pptx"}
EXCEL_SUFFIXES = {".xlsx"}
HTML_SUFFIXES = {".html", ".htm"}
SUPPORTED_SUFFIXES = {".pdf"} | IMAGE_SUFFIXES | OFFICE_SUFFIXES | EXCEL_SUFFIXES | HTML_SUFFIXES

OUTPUT_RULES = """\
出力の書き方（プレーンテキスト）:
- スクリーンリーダーで上から順に聞いて内容が理解できる順番にする。
- 記号で装飾しない。Markdown の #、*、|、--- などは使わない。
- 見出しは単独の行にし、前に空行を入れる。
- 本文は段落ごとにつなげる（行の折り返しで文を切らない）。段落の間は空行。
- 箇条書きは行頭に「・」、番号付きは「1. 」のようにする。
- 表はそのまま並べず、最初に「〜についての表。〇行。」と一言添え、
  行ごとに「項目名：値、項目名：値。」の文章にする。
- 写真・グラフ・ロゴなど文字以外の要素は、内容理解に必要なものだけ
  「［図：〜］」と短く説明する。装飾は省く。
- 元の文書に書かれていないことは書かない。ページの向き・読む順番・レイアウトの説明、
  内容の要約や補足を足さない（足してよいのは、上の図の説明と表の一言だけ）。
- 出力は再構成したテキストだけ。前置きや説明は書かない。
"""

# 日本語以外の文書のとき。翻訳はせず、表の一言・図の説明もその言語で書かせる
LANGUAGE_RULES = """\
言語について:
- 元の文書と同じ言語で書く（翻訳しない）。
- 日本語以外の文書では、表の一言・図の説明・紙面のページ番号の行も、その言語で書く
  （例：英語なら「Table about 〜. 3 rows.」「[Figure: 〜]」「Printed page number: 38」）。
"""

VISUAL_SYSTEM_PROMPT = f"""\
あなたは視覚障害者のための情報保障を担当しています。
印刷物・スライド・文書のページ画像と、そのページから読み取った文字情報を受け取り、
読み上げ用のテキストに再構成してください。

文字情報について:
- 「OCR 結果」は行ごとの文字と位置。文字の正確さの基本とする。
- 「埋め込みテキスト」は PDF に含まれていた文字データ。Word や PowerPoint から作った
  PDF では正確だが、スキャンした PDF では文字化けしていることがある。
  画像と照らし合わせて、正しいほうを使う。
- 明らかな誤認識だけを画像を見て直す。どちらも読み落とした文字
  （濃い背景の上の文字、表の中の文字など）は画像から補う。

レイアウトについて:
- 段組み・縦書き・横書きの混在、囲み記事、図のキャプションを正しく扱い、
  人が読む自然な順番にする。段の途中で別の段の文が混ざらないようにする。
- 柱（各ページ上部の繰り返し見出し）、スライドのフッター、スライド番号は省く。
- ページの最初や最後で文が途中で切れていたら（前後のページに続く文）、切れたところまでを
  そのまま書く。続きを推測して補ったり、文を締めくくったりしない。
- 紙面にページ番号が印刷されている場合は、出力の最初の行に
  「紙面のページ番号：38」のように書く（見開きなら「紙面のページ番号：38、39」）。
  本文中ではページ番号を繰り返さない。印刷されていなければこの行は書かない
  （「印刷はありません」のようにも書かない）。

{LANGUAGE_RULES}
{OUTPUT_RULES}"""

EXCEL_SYSTEM_PROMPT = f"""\
あなたは視覚障害者のための情報保障を担当しています。
Excel のシートの中身（セル番地と値の一覧、結合セルの情報）を受け取り、
読み上げ用のテキストに再構成してください。

- シートの中にある表・見出し・注記を見分ける。1 シートに複数の表があることもある。
- 結合セルは、その範囲の見出しとして扱う。
- 数値は単位や桁区切りを保ち、読み間違えにくい形にする。
- 内容が「（続き）」の場合は、前の部分の続きとして見出しや表の説明を繰り返さず、
  行の文章だけを続ける。

{LANGUAGE_RULES}
{OUTPUT_RULES}"""

HTML_SYSTEM_PROMPT = f"""\
あなたは視覚障害者のための情報保障を担当しています。
Web ページの HTML（スクリプトやスタイルは除去済み）を受け取り、
読み上げ用のテキストに再構成してください。

- 本文を中心にする。ナビゲーション、パンくず、広告、SNS ボタン、フッターの
  定型リンク集などは省く。
- 画像は alt テキストを手がかりに、内容理解に必要なものだけ説明する。
- リンクは文中の言葉として残し、URL は書かない。
- 内容が「（続き）」の場合は、前の部分の続きとして書く。

{LANGUAGE_RULES}
{OUTPUT_RULES}"""


@dataclass
class Section:
    """出力の 1 区切り（ページ、シートなど）。"""

    label: str
    text: str
    number: int | None = None  # 何ページ目・何枚目か（ページのない形式は None）
    image: bytes | None = None  # 元のページの縮小画像（JPEG）。画面で本文と見比べるのに使う


# ---------------------------------------------------------------- Claude 呼び出し


class Progress:
    """変換の進み具合。画面が途中で問い合わせて、いまどの工程か・何ページ終わったかを出す。

    stages は工程の名前の並び。current はいまの工程の番号、done / total はその工程の中の数（なければ None）。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.stages: list[str] = []
        self.current = -1
        self.done: int | None = None
        self.total: int | None = None
        self.unit = ""

    def plan(self, stages: list[str]) -> None:
        with self._lock:
            self.stages = stages
            self.current = -1

    def start(self, stage: str, total: int | None = None, unit: str = "") -> None:
        with self._lock:
            if stage not in self.stages:
                self.stages.append(stage)
            self.current = self.stages.index(stage)
            self.done = 0 if total else None
            self.total = total
            self.unit = unit

    def set_done(self, done: int) -> None:
        with self._lock:
            self.done = done

    def advance(self) -> None:
        with self._lock:
            self.done = (self.done or 0) + 1

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "stages": list(self.stages),
                "current": self.current,
                "done": self.done,
                "total": self.total,
                "unit": self.unit,
            }


STAGE_OFFICE = "Word・PowerPoint の PDF 化"
STAGE_RENDER = "ページの画像化"
STAGE_OCR = "文字の読み取り（OCR）"
STAGE_CLAUDE = "AI による読み上げテキストの作成"  # モデルは Claude とは限らない
STAGE_EXTRACT = "内容の取り出し"
STAGE_SAVE = "保存"


def run_parallel(fn, items: list, progress: Progress | None = None) -> list:
    def run(item):
        result = fn(item)
        if progress:
            progress.advance()
        return result

    with ThreadPoolExecutor(max_workers=PARALLEL_REQUESTS) as pool:
        return list(pool.map(run, items))


# ---------------------------------------------------------------- 見た目で処理する形式


def office_to_pdf(path: Path, workdir: Path) -> Path:
    """LibreOffice で Word / PowerPoint を PDF にする。"""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise RuntimeError("LibreOffice が見つかりません。Docker 版のバックエンドで実行してください。")
    outdir = workdir / "pdf"
    # LibreOffice は設定フォルダ（プロファイル）を 1 つしか同時に使えず、見積もり・サムネイル・変換が
    # 同時に走ると片方が失敗する。呼ぶたびに作業フォルダの中の別のプロファイルを使う。
    profile = (workdir / "lo_profile").resolve().as_uri()
    subprocess.run(
        [soffice, f"-env:UserInstallation={profile}", "--headless", "--convert-to", "pdf", "--outdir", str(outdir), str(path)],
        check=True,
        capture_output=True,
        timeout=300,
    )
    return outdir / f"{path.stem}.pdf"


@dataclass
class PageImage:
    path: Path
    embedded_text: str = ""
    hint: str = ""  # 元ファイルから取った補足情報（画像の代替テキストなど）
    alt_texts: list[str] = field(default_factory=list)  # PDF に書かれた、このページの図の代替テキスト


def pdf_alt_texts(page) -> list[str]:
    """タグ付き PDF のこのページにある図などの代替テキスト（作った人が書いた説明）。

    Word を LibreOffice で PDF にしたときも、図の代替テキストはここに残る。読めなければ空。
    PDFIUM_LOCK の中で呼ぶこと。
    """
    found: list[str] = []

    def walk(element, depth: int) -> None:
        if not element or depth > 50:
            return
        size = pdfium_c.FPDF_StructElement_GetAltText(element, None, 0)
        if size > 2:  # UTF-16LE で、終わりの 0（2 バイト）を含む
            buf = ctypes.create_string_buffer(size)
            pdfium_c.FPDF_StructElement_GetAltText(element, buf, size)
            text = " ".join(buf.raw[: size - 2].decode("utf-16-le", "replace").split())
            if text and text not in found:
                found.append(text)
        for i in range(pdfium_c.FPDF_StructElement_CountChildren(element)):
            walk(pdfium_c.FPDF_StructElement_GetChildAtIndex(element, i), depth + 1)

    try:
        tree = pdfium_c.FPDF_StructTree_GetForPage(page.raw)
        if not tree:
            return []
        try:
            for i in range(pdfium_c.FPDF_StructTree_CountChildren(tree)):
                walk(pdfium_c.FPDF_StructTree_GetChildAtIndex(tree, i), 0)
        finally:
            pdfium_c.FPDF_StructTree_Close(tree)
    except Exception as e:  # 代替テキストは補いなので、読めなくても変換は続ける
        print(f"警告: PDF の代替テキストを読めませんでした: {e}", file=sys.stderr)
    return found


@dataclass
class SlideInfo:
    number: int  # PowerPoint 上のスライド番号（1 から）
    hidden: bool
    alt_texts: list[str]
    text: str  # スライド上の文字（図形・表）。PDF 化で欠けたときの補い


def shape_texts(shapes) -> list[str]:
    """スライドの図形から文字を取り出す。グループ図形の中も見る。表は行ごとに「 | 」でつなぐ。"""
    texts = []
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            texts.extend(shape_texts(shape.shapes))
        elif shape.has_table:
            for row in shape.table.rows:
                texts.append(" | ".join(cell.text.strip() for cell in row.cells))
        elif shape.has_text_frame and shape.text_frame.text.strip():
            texts.append(shape.text_frame.text.strip())
    return texts


def pptx_slides(path: Path) -> list[SlideInfo]:
    """PowerPoint のスライド番号・非表示かどうか・画像の代替テキストを読む。

    LibreOffice は非表示スライドを PDF に含めないので、PDF のページ番号と
    スライド番号の対応付けにこの情報を使う。発表者ノートは出力しない方針なので読まない。
    """
    slides = []
    for i, slide in enumerate(Presentation(str(path)).slides, start=1):
        hidden = slide._element.get("show") == "0"
        alt_texts = [d.strip() for d in slide._element.xpath(".//p:cNvPr/@descr") if d.strip()]
        slides.append(SlideInfo(i, hidden, alt_texts, "\n".join(shape_texts(slide.shapes))))
    return slides


# ---------------------------------------------------------------- 準備の使い回し

# 選んだファイルの準備（PDF・ページの画像・OCR の結果）を置く場所。コンテナの一時領域に置き、
# 1 時間使わなかったものは消す
PREP_DIR = Path(os.environ.get("YOMIOKOSHI_PREP_DIR", Path(tempfile.gettempdir()) / "yomiokoshi-prep"))
PREP_TTL_SECONDS = 3600

_prep_locks: dict[str, dict[str, threading.Lock]] = {}
_prep_locks_guard = threading.Lock()


def _locks(key: str) -> dict[str, threading.Lock]:
    with _prep_locks_guard:
        return _prep_locks.setdefault(key, {"pdf": threading.Lock(), "pages": threading.Lock(), "ocr": threading.Lock()})


def cleanup_prepared() -> None:
    """しばらく使っていない準備を消す。"""
    if not PREP_DIR.exists():
        return
    limit = time.time() - PREP_TTL_SECONDS
    for d in PREP_DIR.iterdir():
        try:
            if d.stat().st_mtime < limit:
                shutil.rmtree(d, ignore_errors=True)
        except FileNotFoundError:
            pass


class Prepared:
    """選んだファイルの準備。サムネイル・見積もり・変換で使い回す。

    ファイルの中身（SHA-256）ごとに作業フォルダを持ち、PDF（Word・PowerPoint を変換したもの）、
    ページの画像、OCR の結果を一度だけ作って置いておく。サムネイルと見積もりは同時に走るので、
    作る処理ごとに鍵をかけ、片方が作っているあいだはもう片方が待ってから使う。
    """

    def __init__(self, data: bytes, suffix: str) -> None:
        cleanup_prepared()
        self.suffix = suffix
        self.key = hashlib.sha256(data).hexdigest()[:32]
        self.dir = PREP_DIR / self.key
        self.locks = _locks(self.key)
        self.input = self.dir / f"input{suffix}"
        with self.locks["pdf"]:
            self.dir.mkdir(parents=True, exist_ok=True)
            if not self.input.exists():
                tmp = self.dir / f".input{suffix}.tmp"
                tmp.write_bytes(data)
                tmp.rename(self.input)
        self.touch()

    @classmethod
    def from_path(cls, path: Path) -> "Prepared":
        return cls(path.read_bytes(), path.suffix.lower())

    def touch(self) -> None:
        os.utime(self.dir)

    def pdf(self) -> Path:
        """PDF のパス。Word・PowerPoint は LibreOffice で一度だけ PDF にする。"""
        if self.suffix not in OFFICE_SUFFIXES:
            return self.input
        with self.locks["pdf"]:
            out = self.dir / "pdf" / "input.pdf"
            if not out.exists():
                office_to_pdf(self.input, self.dir)
                shutil.rmtree(self.dir / "lo_profile", ignore_errors=True)
            self.touch()
            return out

    def page_images(self, numbers: list[int] | None = None) -> list[PageImage]:
        """ページの画像（numbers は 1 から数えたページ番号。None なら全ページ）。描いてあるページは描き直さない。"""
        if self.suffix in IMAGE_SUFFIXES:
            return [PageImage(self.input)]
        pdf_path = str(self.pdf())
        pages_dir = self.dir / "pages"
        result = []
        with self.locks["pages"]:
            pages_dir.mkdir(exist_ok=True)
            with PDFIUM_LOCK:
                pdf = pypdfium2.PdfDocument(pdf_path)
                try:
                    wanted = numbers or list(range(1, len(pdf) + 1))
                    for n in wanted:
                        page = pdf[n - 1]
                        out = pages_dir / f"page_{n:04d}.png"
                        if not out.exists():
                            tmp = pages_dir / f".page_{n:04d}.tmp.png"
                            page.render(scale=PDF_DPI / 72).to_pil().save(tmp)
                            tmp.rename(out)
                        result.append(
                            PageImage(out, page.get_textpage().get_text_bounded().strip(), alt_texts=pdf_alt_texts(page))
                        )
                finally:
                    pdf.close()
            self.touch()
        return result

    def ocr(self, images: list[Path], progress: Progress | None = None) -> dict[str, list[dict]]:
        """OCR の結果。読んだことのあるページは読み直さない。"""
        ocr_dir = self.dir / "ocr"
        with self.locks["ocr"]:
            ocr_dir.mkdir(exist_ok=True)
            cached = {img.name: ocr_dir / f"{img.stem}.json" for img in images}
            missing = [img for img in images if not cached[img.name].exists()]
            if progress:
                progress.set_done(len(images) - len(missing))
            if missing:
                work = Path(tempfile.mkdtemp(dir=self.dir))
                try:
                    fresh = run_ocr(missing, work, progress, offset=len(images) - len(missing))
                finally:
                    shutil.rmtree(work, ignore_errors=True)
                for name, lines in fresh.items():
                    cached[name].write_text(json.dumps(lines, ensure_ascii=False))
            self.touch()
            return {img.name: json.loads(cached[img.name].read_text()) for img in images}


THUMBNAIL_WIDTH = 480
# 本文の横に並べる元のページの画像。文字が読める程度の大きさにし、容量を抑えるため JPEG にする
PAGE_PREVIEW_EDGE = 1400
PAGE_PREVIEW_QUALITY = 80


def page_preview(path: Path) -> bytes:
    image = Image.open(path).convert("RGB")
    image.thumbnail((PAGE_PREVIEW_EDGE, PAGE_PREVIEW_EDGE))
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=PAGE_PREVIEW_QUALITY, optimize=True)
    return buf.getvalue()


def thumbnail(prep: "Prepared") -> tuple[bytes, int] | None:
    """1 ページ目（1 枚目のスライド）の縮小画像（PNG）と、全体のページ数（スライドは枚数）を返す。

    PowerPoint の枚数は非表示スライドも含めて数える（変換結果の「全N枚」と合わせる）。
    ページのない形式（Excel・HTML）は None。
    """
    suffix = prep.suffix
    if suffix in IMAGE_SUFFIXES:
        image, pages = Image.open(prep.input), 1
    elif suffix == ".pdf" or suffix in OFFICE_SUFFIXES:
        pdf_path = str(prep.pdf())
        with PDFIUM_LOCK:
            pdf = pypdfium2.PdfDocument(pdf_path)
            try:
                count = len(pdf)
                page = pdf[0]
                image = page.render(scale=THUMBNAIL_WIDTH / page.get_width()).to_pil()
            finally:
                pdf.close()
        pages = len(pptx_slides(prep.input)) if suffix == ".pptx" else count
    else:
        return None
    image = image.convert("RGB")
    image.thumbnail((THUMBNAIL_WIDTH, THUMBNAIL_WIDTH * 2))
    buf = io.BytesIO()
    image.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), pages


def run_ocr(
    images: list[Path], workdir: Path, progress: Progress | None = None, offset: int = 0
) -> dict[str, list[dict]]:
    """ndlocr-lite をまとめて実行し、画像ごとの行データを返す。

    1 回の実行で全ページを読むので、出力ファイルの数を見て、何ページ終わったかを progress に伝える。
    """
    src = workdir / "ocr_src"
    dst = workdir / "ocr_out"
    src.mkdir()
    dst.mkdir()
    for img in images:
        (src / img.name).symlink_to(img.resolve())
    proc = subprocess.Popen(
        ["ndlocr-lite", "--sourcedir", str(src), "--output", str(dst)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    while proc.poll() is None:
        if progress:
            progress.set_done(offset + len(list(dst.glob("*.json"))))
        time.sleep(0.5)
    stderr = proc.stderr.read() if proc.stderr else b""
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, "ndlocr-lite", stderr=stderr)
    result = {}
    for img in images:
        data = json.loads((dst / f"{img.stem}.json").read_text())
        result[img.name] = [line for block in data["contents"] for line in block]
    return result


def format_ocr_lines(lines: list[dict]) -> str:
    rows = []
    for line in lines:
        xs = [p[0] for p in line["boundingBox"]]
        ys = [p[1] for p in line["boundingBox"]]
        direction = "縦" if line.get("isVertical") == "true" else "横"
        rows.append(f"[{line['id']}] ({min(xs)},{min(ys)})-({max(xs)},{max(ys)}) {direction} {line['text']}")
    return "\n".join(rows)


def encode_image(path: Path) -> tuple[str, float]:
    """画像を縮小して base64 にする。縮小率も返す（OCR 座標の換算用）。"""
    img = Image.open(path).convert("RGB")
    scale = min(1.0, MAX_IMAGE_EDGE / max(img.size))
    if scale < 1.0:
        img = img.resize((round(img.width * scale), round(img.height * scale)))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return base64.standard_b64encode(buf.getvalue()).decode(), scale


NO_PAGE_NUMBER_LINE = re.compile(r"^紙面のページ番号.*(ありません|なし|ない).*\n*", re.M)


def strip_no_page_number(text: str) -> str:
    """「紙面のページ番号はありません」のような、指示に反して書かれた行を取り除く。"""
    return NO_PAGE_NUMBER_LINE.sub("", text).strip()


@dataclass
class Plan:
    """Claude に頼む前までの準備の結果。

    requests を Claude に送り、返ってきた文章を順に assemble(plan, texts) に渡すと区切りができる。
    すぐ返事を待つ変換（convert）と、ゆっくり変換（batch.py）のどちらも、これを使う。
    meta と previews は JSON・ファイルに残せる形にしてあり、ゆっくり変換では保存しておいて、
    終わったときに組み立てる。
    """

    kind: str  # "visual" / "excel" / "html"
    requests: list[Request]
    meta: dict = field(default_factory=dict)
    previews: list[bytes] = field(default_factory=list)  # 元のページの縮小画像（requests と同じ順）


def plan_visual(prep: Prepared, progress: Progress, ocr: bool = True) -> Plan:
    """ocr が偽なら OCR をせず、どのページも読み取った行なしとする（偽の LLM で試すとき）。"""
    suffix = prep.suffix
    progress.plan(
        ([STAGE_OFFICE] if suffix in OFFICE_SUFFIXES else []) + [STAGE_RENDER, STAGE_OCR, STAGE_CLAUDE, STAGE_SAVE]
    )
    slides = pptx_slides(prep.input) if suffix == ".pptx" else []
    if suffix in OFFICE_SUFFIXES:
        progress.start(STAGE_OFFICE)
        prep.pdf()
    progress.start(STAGE_RENDER)
    pages = prep.page_images()

    shown = [s for s in slides if not s.hidden]
    if slides and len(shown) != len(pages):
        print(f"警告: 表示スライド {len(shown)} 枚と PDF {len(pages)} ページが一致しません", file=sys.stderr)
        shown = []
    for page, slide in zip(pages, shown):
        hints = []
        if slide.text:
            hints.append(
                "PowerPoint ファイルから直接取り出したこのスライドの文字（正確。ただし並び順は"
                "レイアウトと一致しない。画像に見えていない文字があれば、描画で欠けたものなので補う）:\n"
                + slide.text
            )
        if slide.alt_texts:
            hints.append("スライド内の画像に設定された代替テキスト:\n" + "\n".join(f"・{t}" for t in slide.alt_texts))
        page.hint = "\n\n".join(hints)
    if not slides:
        # Word・PDF：PDF に残っている図の代替テキスト（PowerPoint は上で元のファイルから取っている）
        for page in pages:
            if page.alt_texts:
                page.hint = "このページの図・画像に、作成者が設定した代替テキスト（図の説明に使う）:\n" + "\n".join(
                    f"・{t}" for t in page.alt_texts
                )

    progress.start(STAGE_OCR, len(pages), "ページ")
    if ocr:
        ocr_lines = prep.ocr([p.path for p in pages], progress)
    else:
        ocr_lines = {p.path.name: [] for p in pages}
        progress.set_done(len(pages))

    requests = []
    for page in pages:
        data, scale = encode_image(page.path)
        text = (
            f"OCR 結果（座標は元画像の px。添付画像は元画像を {scale:.3f} 倍に縮小したもの）:\n"
            f"[行番号] (左,上)-(右,下) 向き テキスト\n{format_ocr_lines(ocr_lines[page.path.name])}"
        )
        if page.embedded_text:
            text += f"\n\n埋め込みテキスト:\n{page.embedded_text}"
        if page.hint:
            text += f"\n\n{page.hint}"
        content = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}},
            {"type": "text", "text": text},
        ]
        requests.append(Request(page.path.name, VISUAL_SYSTEM_PROMPT, content))
    return Plan(
        kind="visual",
        requests=requests,
        meta={
            "suffix": suffix,
            "slides": [{"number": s.number, "hidden": s.hidden} for s in slides],
            "shown": [s.number for s in shown],
        },
        previews=[page_preview(p.path) for p in pages],
    )


def assemble_visual(plan: Plan, texts: list[str]) -> list[Section]:
    suffix = plan.meta["suffix"]
    texts = [strip_no_page_number(t) for t in texts]
    previews = plan.previews
    if suffix in IMAGE_SUFFIXES:
        return [Section("", texts[0], number=1, image=previews[0])]
    # 何枚目・何ページ目かは利用者にとって重要なので、1 ページだけでも必ず付ける。
    slides, shown = plan.meta["slides"], plan.meta["shown"]
    if shown:
        # 番号は PowerPoint 上の番号に合わせる。非表示スライドも番号を飛ばさずに残す。
        total = len(slides)
        by_number = {n: (t, img) for n, t, img in zip(shown, texts, previews)}
        # 非表示のスライドは PDF にならないので、画像はない
        return [
            Section(
                f"{s['number']}枚目（全{total}枚）",
                by_number.get(s["number"], ("非表示のスライドです。", None))[0],
                number=s["number"],
                image=by_number.get(s["number"], (None, None))[1],
            )
            for s in slides
        ]
    total = len(texts)
    unit, counter = ("枚", "枚目") if suffix == ".pptx" else ("ページ", "ページ目")
    return [
        Section(f"{i}{counter}（全{total}{unit}）", t, number=i, image=img)
        for i, (t, img) in enumerate(zip(texts, previews), start=1)
    ]


# ---------------------------------------------------------------- 構造で処理する形式


def excel_chunks(path: Path) -> list[tuple[str, str]]:
    """シートごとに、セル一覧のテキストを行数で区切って返す。(シート名, テキスト) のリスト。"""
    # 計算結果（data_only）を使う。Excel 以外のツールで作られ計算結果が保存されていない
    # セルは、数式を渡す（Claude が計算する）。
    wb = openpyxl.load_workbook(path, data_only=True)
    formulas = openpyxl.load_workbook(path)
    chunks = []
    for ws in wb.worksheets:
        if ws.sheet_state != "visible":
            continue
        fws = formulas[ws.title]
        rows = []
        for row in ws.iter_rows():
            cells = []
            for c in row:
                value = c.value if c.value is not None else fws[c.coordinate].value
                if value is not None and str(value).strip():
                    cells.append(f"{c.coordinate}: {value}")
            if cells:
                rows.append(" | ".join(cells))
        if not rows:
            continue
        merged = ", ".join(str(r) for r in ws.merged_cells.ranges)
        header = f"シート名: {ws.title}\n" + (f"結合セル: {merged}\n" if merged else "")
        for start in range(0, len(rows), EXCEL_ROWS_PER_CHUNK):
            part = rows[start : start + EXCEL_ROWS_PER_CHUNK]
            prefix = header if start == 0 else f"シート名: {ws.title}（続き）\n"
            chunks.append((ws.title, prefix + "\n".join(part)))
    return chunks


def html_chunks(path: Path) -> list[str]:
    """HTML から不要な要素と属性を取り除き、長ければ区切って返す。"""
    soup = BeautifulSoup(path.read_bytes(), "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "iframe", "template", "link", "meta"]):
        tag.decompose()
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    keep = {"alt", "colspan", "rowspan", "scope", "role", "aria-label", "lang"}
    for tag in soup.find_all(True):
        tag.attrs = {k: v for k, v in tag.attrs.items() if k in keep}

    title = soup.title.get_text(strip=True) if soup.title else ""
    body = soup.body or soup
    chunks, current = [], ""
    for child in body.children:
        piece = str(child).strip()
        if not piece:
            continue
        if current and len(current) + len(piece) > HTML_CHARS_PER_CHUNK:
            chunks.append(current)
            current = ""
        current += piece + "\n"
    if current:
        chunks.append(current)
    head = f"ページタイトル: {title}\n" if title else ""
    return [head + c if i == 0 else "（続き）\n" + c for i, c in enumerate(chunks)]


def plan_excel(path: Path, progress: Progress) -> Plan:
    progress.plan([STAGE_EXTRACT, STAGE_CLAUDE, STAGE_SAVE])
    progress.start(STAGE_EXTRACT)
    chunks = excel_chunks(path)
    return Plan(
        kind="excel",
        requests=[
            Request(f"シート {sheet}", EXCEL_SYSTEM_PROMPT, [{"type": "text", "text": text}])
            for sheet, text in chunks
        ],
        meta={"sheets": [sheet for sheet, _ in chunks]},
    )


def assemble_excel(plan: Plan, texts: list[str]) -> list[Section]:
    sections: list[Section] = []
    for sheet, text in zip(plan.meta["sheets"], texts):
        if sections and sections[-1].label == f"シート「{sheet}」":
            sections[-1].text += "\n\n" + text
        else:
            sections.append(Section(f"シート「{sheet}」", text))
    return sections


def plan_html(path: Path, progress: Progress) -> Plan:
    progress.plan([STAGE_EXTRACT, STAGE_CLAUDE, STAGE_SAVE])
    progress.start(STAGE_EXTRACT)
    return Plan(
        kind="html",
        requests=[Request(path.name, HTML_SYSTEM_PROMPT, [{"type": "text", "text": c}]) for c in html_chunks(path)],
    )


def assemble_html(plan: Plan, texts: list[str]) -> list[Section]:
    return [Section("", "\n\n".join(texts))]


def make_plan(prep: Prepared, progress: Progress | None = None, model: str | None = None) -> Plan:
    """Claude に頼む前までの準備をする。model は頼むモデル（偽の LLM なら、設定しだいで OCR を飛ばす）。"""
    progress = progress or Progress()
    if prep.suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(f"対応していない形式です: {prep.suffix}")
    if prep.suffix in EXCEL_SUFFIXES:
        return plan_excel(prep.input, progress)
    if prep.suffix in HTML_SUFFIXES:
        return plan_html(prep.input, progress)
    found = llm.find(model) if model else None
    return plan_visual(prep, progress, ocr=not (found and found.dev and not found.fake.ocr))


def assemble(plan: Plan, texts: list[str]) -> list[Section]:
    """Claude の返事（requests と同じ順）から区切りを組み立てる。"""
    return {"visual": assemble_visual, "excel": assemble_excel, "html": assemble_html}[plan.kind](plan, texts)


# ---------------------------------------------------------------- 入口


def convert(
    path: Path, usage: Usage, progress: Progress | None = None, prep: Prepared | None = None
) -> list[Section]:
    """ファイルを読み上げ用テキストに変換し、区切り（ページ・シート）ごとに返す（すぐ返事を待つ変換）。

    Claude の使用量と料金は usage に足される。サムネイル・見積もりで作った準備（prep）があれば使う。
    """
    progress = progress or Progress()
    plan = make_plan(prep or Prepared.from_path(path), progress, usage.model)
    progress.start(STAGE_CLAUDE, len(plan.requests), "ページ" if plan.kind == "visual" else "区切り")
    texts = run_parallel(lambda r: llm.call(r.system, r.content, r.name, usage), plan.requests, progress)
    return assemble(plan, texts)


def to_text(sections: list[Section]) -> str:
    """区切りをつないで 1 つのテキストにする。

    区切りの見出し（「3ページ目（全10ページ）」など）は単独の行にする。
    「ページ目」「枚目」で検索すれば区切りに移動できる。
    """
    parts = [f"{s.label}\n\n{s.text}" if s.label else s.text for s in sections]
    return "\n\n\n".join(parts) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, default=Path("output"))
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    out_file = args.out / f"{args.input.stem}.txt"
    usage = Usage()
    out_file.write_text(to_text(convert(args.input, usage)))
    print(out_file)
    cost = usage.to_dict()
    print(f"料金: ${cost['usd']:.4f}（約{cost['jpy']:.1f}円）", file=sys.stderr)


if __name__ == "__main__":
    main()
