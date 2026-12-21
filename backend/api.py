"""情報保障アプリの API サーバー。

変換した結果は保存しておき（store.py）、あとから開き直したり、チャットで直したりできる。
チャットで書き換わるたびに新しい版を作り、どの版を使うかは利用者が選べる。
"""

import asyncio
import hashlib
import os
import subprocess
import threading
import time
import unicodedata
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import jobs
import pages
import store
import chat as chat_module
from chat import MAX_HISTORY_TURNS, chat
import llm
from llm import Usage
from estimate import estimate
import language
import speech
import translate
from pipeline import STAGE_SAVE, SUPPORTED_SUFFIXES, Prepared, Progress, convert, thumbnail

# ほぼローカルで使うので大きめにしている。料金はファイルの大きさではなくページ数で決まる。
MAX_UPLOAD_MB = 200
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024


# ゆっくり変換（Batch API）の状態を確かめる間隔（秒）
POLL_SECONDS = 30


async def poll_loop() -> None:
    while True:
        try:
            await run_in_threadpool(jobs.poll_jobs)
        except Exception as e:  # 確認の失敗で止まらないように
            print(f"ゆっくり変換の確認に失敗: {e!r}")
        await asyncio.sleep(POLL_SECONDS)


@asynccontextmanager
async def lifespan(_: FastAPI):
    store.init()
    translate.load_custom_languages()
    for job_id in jobs.recover_jobs():
        launch_now_job(job_id)
    poller = asyncio.create_task(poll_loop())
    yield
    poller.cancel()


app = FastAPI(title="yomiokoshi API", lifespan=lifespan)


@app.middleware("http")
async def reject_other_sites(request: Request, call_next):
    """よそのサイトのページから送られた変換・チャット・削除などを断る。

    認証がないので、断らないと、利用者が開いた別のサイトがこっそりファイルを送り込み、
    API キーで変換させること（結果は読めないが料金がかかる）ができてしまう。
    ブラウザは書き込みの要求に、送り元のページを Origin で必ず付ける。curl などは付けないので通す。
    """
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin is not None:
            same = urlsplit(origin).netloc.lower() == request.headers.get("host", "").lower()
        else:
            same = request.headers.get("sec-fetch-site", "none") in ("same-origin", "none")
        if not same:
            # 送られてきた中身を読み捨ててから返す（途中で切ると、間にいる Vite の転送が乱れる）
            async for _ in request.stream():
                pass
            return JSONResponse({"detail": "ほかのサイトからの操作は受け付けません。"}, status_code=403)
    return await call_next(request)


# 組み立て済みの画面の置き場所。1 つのコンテナで動かすとき（Dockerfile）だけ設定される。
# 開発のとき（compose.yaml）は Vite が画面を配るので使わない。
STATIC_DIR = os.environ.get("YOMIOKOSHI_STATIC_DIR")
if STATIC_DIR:
    # 知らない名前で開かれたら断る（よそのサイトが名前の解決をすり替えて読みに来るのを防ぐ）。
    extra = os.environ.get("YOMIOKOSHI_ALLOWED_HOSTS", "").split(",")
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["localhost", "127.0.0.1", *(h.strip() for h in extra if h.strip())],
    )


class Cost(BaseModel):
    """1 回の操作で使ったトークン数と料金。"""

    model: str = Field(default_factory=lambda: llm.default_model().id)
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    requests: int
    usd: float
    jpy: float
    usd_jpy_rate: float
    batch: bool = False
    """ゆっくり変換（Batch API、半額）で払ったか"""


def cost_dict(usage: Usage) -> dict:
    return usage.to_dict()


class DocumentSummary(BaseModel):
    """これまでの変換の一覧の 1 件。本文は含まない。"""

    id: int
    source_name: str
    """元のファイル名"""
    filename: str
    """ダウンロード用のファイル名（.txt）"""
    pages: int | None
    page_unit: str
    """「ページ」か「枚」"""
    has_thumbnail: bool
    has_original: bool
    conversion_seconds: float | None
    """変換にかかった時間（秒）。ゆっくり変換は送ってから保存までの時間。記録する前の文書は None"""
    """元の入力ファイルを取り出せるか（この機能より前に変換したものは False）"""
    created_at: str
    updated_at: str
    """最後に版が増えた日時"""
    version_count: int
    current_version: int
    """使う版の番号"""
    total_usd: float
    total_jpy: float
    """変換とチャットの料金の合計"""
    translation_names: list[str] = []
    """翻訳のある言語の、画面に出す名前（英語・やさしい日本語など。決まった言語が先）"""
    has_audio: bool = False
    """どれかの版に音声ファイルがあるか"""


class VersionInfo(BaseModel):
    id: int
    lang: str = ""
    """言語。原文は空文字、翻訳は en・zh-Hans・ja-easy など。番号は言語ごとに数える"""
    number: int
    origin: Literal["convert", "chat", "edit", "translate", "rest"]
    instruction: str | None
    """チャットで修正したときの指示。手で修正したときは直したページ（「3ページ目」など）"""
    parent_number: int | None
    """どの版をもとに直したか"""
    parent_lang: str | None = None
    """もとにした版の言語（翻訳の版では原文の空文字）"""
    cost: Cost | None = None
    """その版を作ったときの使用量と料金（翻訳の版だけ。変換は conversion_cost、チャットはやりとりの cost）"""
    chars: int
    """文字数（空白と改行を除く。見積もりの文字数と同じ数え方）"""
    created_at: str


class MessageOut(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    content: str
    base_version: int | None
    """どの版に対するやりとりか"""
    base_lang: str | None = None
    """その版の言語"""
    created_version: int | None
    """この返事で作った版（書き換えがなければ null）"""
    cost: Cost | None
    created_at: str


class TranslationOut(BaseModel):
    """翻訳の言語ごとの、使う版と本文。"""

    lang: str
    """en・zh-Hans・ja-easy など"""
    current_version_id: int
    current_version: int
    text: str


class CustomLanguage(BaseModel):
    """名前で指定した翻訳の言語（タイ語など）。区切りの行の形は {n}（番号）と {total}（全体の数）を含む。"""

    code: str
    """BCP 47 の言語タグ。版の言語と、本文の lang 属性に使う"""
    label: str
    page: str
    slide: str
    figure: str
    """図の説明の言葉（[ภาพ: 〜] の ภาพ）"""


class ExtraCost(BaseModel):
    kind: str
    """language_name（言語の名前の確認）・convert_rest（残りのページの変換）・speech（音声ファイル）"""
    note: str
    """入力された名前など"""
    cost: Cost
    created_at: str


class DocumentDetail(DocumentSummary):
    conversion_cost: Cost
    chat_usd: float
    chat_jpy: float
    translation_usd: float = 0.0
    translation_jpy: float = 0.0
    """翻訳の料金の合計"""
    current_version_id: int
    text: str
    """使う版の本文（原文）"""
    versions: list[VersionInfo]
    """すべての言語の版（原文が先、言語ごとに番号の順）"""
    messages: list[MessageOut]
    translations: list[TranslationOut] = []
    """翻訳の言語ごとの使う版と本文"""
    source_lang: str = "ja"
    """原文の言語（ja・en・zh-Hans・zh-Hant・ko・other）"""
    source_lang_detected: bool = False
    """LLM で判定したか（false なら文字の種類からの推定。画面で直したものは true）"""
    lang_cost: Cost | None = None
    """原文の言語の判定の使用量と料金"""
    page_images: list[int]
    """元のページの画像がある番号（本文の「3ページ目」「5枚目」と同じ番号）"""
    extra_costs: list[ExtraCost] = []
    """版にならない LLM の呼び出し（言語の名前の確認）の料金"""
    languages: list[CustomLanguage] = []
    """この文書の版にある、名前で指定した言語の形"""
    rests: "list[RestInfo]" = []
    """途中までで保存した版の、残りのページ（言語ごとに 1 つ。残りを変換・翻訳できるとき）"""
    audio: "list[AudioInfo]" = []
    """音声ファイルのある版と、音声を作っている途中の版（版ごとに 1 つ）"""


class RestInfo(BaseModel):
    """途中までで保存した版の、まだ変換（翻訳）していないページ。"""

    lang: str = ""
    """どの言語の版か（原文は空文字）"""
    job_id: str
    status: str
    """done なら残りを変換できる。running・paused などは、いま変換している途中"""
    remaining: int
    """まだ変換していないページ（区切り）の数"""
    remaining_jpy: float | None
    """残りを変換する見込みの高い方（終わったページの平均から）"""


class AudioInfo(BaseModel):
    """版の音声ファイル（MP3）と、それを作る仕事。"""

    version_id: int
    seconds: float | None = None
    """音声の長さ（秒）。まだファイルがなければ null"""
    bytes: int | None = None
    missing: int = 0
    """まだ音声にしていない区切りの数（途中で終えたとき）"""
    model: str | None = None
    """作ったモデル（models.yaml の id）"""
    created_at: str | None = None
    job_id: str | None = None
    """作っている途中・止まっている・途中で終えた仕事"""
    status: str | None = None
    """その仕事の状態。done なら、残りを音声にできる"""
    remaining_jpy: float | None = None
    """残りの音声ファイル作成の見込みの高い方（円。終わった区切りの平均から）"""


DocumentDetail.model_rebuild()


def audio_infos(doc_id: int) -> list[AudioInfo]:
    out: dict[int, AudioInfo] = {a["version_id"]: AudioInfo(**a) for a in store.list_audio(doc_id)}
    seen: set[int] = set()
    for job in store.speech_jobs(doc_id):
        version_id = job["options"]["speech"]["version_id"]
        if version_id in seen:
            continue  # 新しいものだけ
        seen.add(version_id)
        info = out.setdefault(version_id, AudioInfo(version_id=version_id))
        high = jobs.remaining_estimate(job)
        info.job_id = job["id"]
        info.status = job["status"]
        info.remaining_jpy = round(high * llm.USD_JPY, 1) if high is not None else None
    return list(out.values())


def rest_infos(doc_id: int) -> list[RestInfo]:
    out: dict[str, RestInfo] = {}
    for job in store.rest_jobs(doc_id):
        lang = job["options"].get("translate", {}).get("lang", "")
        if lang in out:
            continue  # 新しいものだけ
        high = jobs.remaining_estimate(job)
        out[lang] = RestInfo(
            lang=lang,
            job_id=job["id"],
            status=job["status"],
            remaining=job["total"] - job["done"],
            remaining_jpy=round(high * llm.USD_JPY, 1) if high is not None else None,
        )
    return list(out.values())


class ConvertResponse(BaseModel):
    document: DocumentDetail
    cost: Cost


# 呼び方（API の従量課金など）
Provider = Literal["api"]


def new_usage(provider: str, model: str | None = None) -> Usage:
    """使用量を数える入れ物を作る。model を省くと既定のモデル。使えないときは 400。"""
    m = llm.find(model) if model else llm.default_model()
    if m is None or m.hidden or not m.enabled:
        raise HTTPException(400, f"{model} は使えるモデルではありません。")
    return Usage(model=m.id)


class ChatRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=chat_module.MAX_INSTRUCTION_CHARS)
    provider: Provider = "api"
    """呼び方（API の従量課金など）"""
    model: str | None = None
    """使うモデル（models.yaml の id）。省略すると既定のモデル"""
    version_id: int | None = None
    """どの版を直すか。省略すると「使う版」"""


class ChatResponse(BaseModel):
    reply: str
    changed: bool
    """新しい版ができたか"""
    document: DocumentDetail
    cost: Cost


class CurrentVersionRequest(BaseModel):
    version_id: int


class PageEditRequest(BaseModel):
    text: str = Field(max_length=200_000)
    """そのページの新しい中身（区切りの行は含めない）"""
    version_id: int | None = None
    """どの版を直すか。省略すると「使う版」"""


class VersionText(BaseModel):
    id: int
    lang: str = ""
    number: int
    text: str


# 翻訳の言語：決まった言語（ja・en・zh-Hans・ja-easy）か、名前で指定して保存した言語の言語タグ
TranslateLang = Annotated[str, Field(min_length=1, max_length=40)]
SourceLang = Literal["ja", "en", "zh-Hans", "zh-Hant", "ko", "other"]


class SourceLangRequest(BaseModel):
    lang: SourceLang


class TranslateRequest(BaseModel):
    lang: TranslateLang
    provider: Provider = "api"
    """呼び方（API の従量課金など）"""
    model: str | None = None
    """使うモデル（models.yaml の id）。省略すると既定のモデル"""
    version_id: int | None = None
    """どの原文の版を訳すか。省略すると原文の「使う版」"""
    job_id: str | None = Field(None, max_length=64)
    """付けると、翻訳中に /api/progress で進み具合を見られる"""


class TranslateEstimateRequest(BaseModel):
    lang: TranslateLang
    version_id: int | None = None


class CostRange(BaseModel):
    usd_low: float
    usd_high: float
    jpy_low: float
    jpy_high: float


class TranslateEstimate(BaseModel):
    """翻訳する前の費用の見積もり（translate.estimate）。"""

    lang: str
    chars: int
    """原文の文字数（空白を除く）"""
    requests: int
    """LLM を呼ぶ回数"""
    usd_low: float
    usd_high: float
    jpy_low: float
    jpy_high: float
    usd_jpy_rate: float
    by_model: dict[str, CostRange]


class LanguageNameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=language.NAME_MAX_CHARS)
    """入力された言語の名前（「タイ語」「Tiếng Việt」など）"""
    provider: Provider = "api"
    model: str | None = None
    """確かめるのは、このモデルと同じ会社の軽いモデル"""


class LanguageNameResponse(BaseModel):
    status: Literal["known", "unknown", "ambiguous"]
    code: str | None = None
    """known のとき、翻訳に使う言語（ja・en・zh-Hans か、名前で指定した言語の言語タグ）"""
    language: CustomLanguage | None = None
    """名前で指定した言語のとき、その形"""
    candidates: list[str] = []
    """ambiguous のときの候補（日本語の名前）"""
    cost: Cost | None = None
    """LLM で確かめたときの料金（前に確かめた名前なら None）"""
    document: DocumentDetail


class TranslateResponse(BaseModel):
    document: DocumentDetail
    cost: Cost


def claude_error(e: Exception) -> HTTPException:
    """Claude の呼び出しの失敗を、画面で原因が分かるエラーにする。

    残高切れは 402（画面は状態コードで見分けて、チャージの案内を出す）。
    """
    # 文は llm の中で、会社に合わせて作ってある
    for kind, status in (
        (llm.MissingKeyError, 503),
        (llm.CreditError, 402),
        (llm.KeyRejectedError, 502),
        (llm.RateLimitError, 429),
        (llm.UnavailableError, 503),
    ):
        if isinstance(e, kind):
            return HTTPException(status, str(e))
    return HTTPException(502, str(e))


def load_document(doc_id: int) -> DocumentDetail:
    doc = store.get_document(doc_id)
    if doc is None:
        raise HTTPException(404, "その変換結果は見つかりません。")
    # 判定していない文書（この機能より前のもの・判定に失敗したもの）は、原文の文字の種類から推定する
    detected = bool(doc.get("source_lang"))
    if not detected:
        source = next(v for v in doc["versions"] if v["lang"] == "" and v["number"] == 1)
        doc["source_lang"] = language.guess(store.get_version(doc_id, source["id"])["text"])
    return DocumentDetail(**doc, source_lang_detected=detected, rests=rest_infos(doc_id), audio=audio_infos(doc_id))


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


class ModelOut(BaseModel):
    id: str
    """models.yaml の id（API に渡すモデル名）"""
    label: str
    """画面に出す名前"""
    provider: str
    batch: bool
    """ゆっくり変換（Batch、半額）が使えるか"""


class Config(BaseModel):
    models: list[ModelOut]
    """画面で選べるモデル。いちばん上が既定"""
    keys_editable: bool
    """画面から API キーを変えられるか（LAN に公開しているときは変えられない）"""
    model_labels: dict[str, str] = {}
    """登録されているすべてのモデルの名前（選択肢に出さない軽いモデルなども。料金の内訳に出す）"""
    dev_models: list[ModelOut] = []
    """偽の LLM（開発用。お金はかからない）。画面のアドレスに ?fake=1 を付けたときだけ選択肢に出す"""
    speech_model: ModelOut | None = None
    """音声ファイルを作るモデル（models.yaml の speech: true のうち、いちばん上）。なければ null"""
    dev_speech_model: ModelOut | None = None
    """偽の LLM の、音声ファイルを作るモデル（?fake=1 のときに使う）"""


def model_out(m: llm.Model | None) -> ModelOut | None:
    return ModelOut(id=m.id, label=m.label, provider=m.provider, batch=m.batch) if m else None


@app.get("/api/config", response_model=Config)
def get_config() -> Config:
    return Config(
        models=[ModelOut(id=m.id, label=m.label, provider=m.provider, batch=m.batch) for m in llm.selectable_models()],
        keys_editable=llm.keys_editable(),
        model_labels={m.id: m.label for m in llm.models()},
        dev_models=[ModelOut(id=m.id, label=m.label, provider=m.provider, batch=m.batch) for m in llm.dev_models()],
        speech_model=model_out(next(iter(llm.speech_models()), None)),
        dev_speech_model=model_out(next(iter(llm.dev_speech_models()), None)),
    )


class KeyStatus(BaseModel):
    provider: str
    label: str
    """画面に出す会社の名前"""
    status: Literal["ok", "missing", "invalid", "unknown"]
    """API キーが使えるか（料金はかからない確かめ方。残高までは分からない）"""
    in_use: bool
    """既定のモデルがこの会社のものか（このキーがないと変換できない）"""
    hint: str | None
    """キーの頭と下 4 桁（例：sk-ant-…AbCd）。自分が入れたキーかを見分けるため。入っていなければ null"""


@app.get("/api/keys", response_model=list[KeyStatus])
def get_key_statuses() -> list[KeyStatus]:
    """会社ごとの API キーの状態。キーそのものは返さない。"""
    return [KeyStatus(**s) for s in llm.key_statuses()]


class KeyIn(BaseModel):
    key: str = Field(max_length=500)


LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


@app.put("/api/keys/{provider}", response_model=list[KeyStatus])
def put_key(provider: str, body: KeyIn, request: Request) -> list[KeyStatus]:
    """画面から API キーを入れ直す。確かめて通ったもの（または確かめられなかったもの）だけ保存する。"""
    if provider not in llm.PROVIDER_LABELS:
        raise HTTPException(404, "その会社のキーは扱っていません。")
    if not llm.keys_editable():
        raise HTTPException(403, "LAN に公開しているときは、画面からキーを変えられません。.env に書いてください。")
    # よそのサイトのページから送られたものは断る（この PC で開いた画面からだけ受け付ける）
    origin = request.headers.get("origin")
    if not origin or urlsplit(origin).hostname not in LOCAL_HOSTS:
        raise HTTPException(403, "この PC で開いた画面からだけ、キーを変えられます。")
    try:
        status = llm.save_key(provider, body.key)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        raise HTTPException(500, f"設定のファイル（.env）に保存できませんでした（{type(e).__name__}）。") from e
    if status == "invalid":
        raise HTTPException(400, f"このキーは {llm.PROVIDER_LABELS[provider]} で通りませんでした。正しいキーか確かめてください。保存していません。")
    return [KeyStatus(**s) for s in llm.key_statuses()]


async def read_upload(file: UploadFile) -> tuple[str, str, bytes]:
    """アップロードされたファイルの名前・拡張子・中身。形式と大きさを確かめる。"""
    # Mac のファイル名は濁点が分かれた形（NFD）で届くことがあるので、ふつうの形（NFC）にそろえる
    filename = unicodedata.normalize("NFC", file.filename or "upload")
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise HTTPException(400, "PDF、Word、PowerPoint、Excel、HTML、画像（PNG・JPEG）のファイルを選んでください。")
    data = await file.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"ファイルが大きすぎます（{MAX_UPLOAD_MB}MB まで）。")
    return filename, suffix, data


@app.post(
    "/api/thumbnail",
    responses={
        200: {
            "content": {"image/png": {}},
            "headers": {"X-Page-Count": {"description": "ページ数（スライドは非表示を含む枚数）"}},
        },
        204: {"description": "ページのない形式（Excel・HTML）"},
    },
)
async def thumbnail_endpoint(file: UploadFile) -> Response:
    """1 ページ目（1 枚目のスライド）のサムネイル画像（PNG）。Claude は呼ばないので料金はかからない。"""
    _, suffix, data = await read_upload(file)
    try:
        # 作った PDF は、見積もり・変換でも使い回す
        prep = await run_in_threadpool(Prepared, data, suffix)
        result = await run_in_threadpool(thumbnail, prep)
    except Exception as e:
        raise HTTPException(422, "サムネイルを作れませんでした。") from e
    if result is None:
        return Response(status_code=204)
    png, pages = result
    # ページ数は、変換にかかる時間の目安を出すのに使う
    return Response(png, media_type="image/png", headers={"X-Page-Count": str(pages)})


# 見積もり・変換中の進み具合。画面が送ってくる job_id ごとに持つ（終わったら消す）
PROGRESS: dict[str, Progress] = {}
# いま変換しているファイル（中身の SHA-256 → ファイル名）と、いま作っている翻訳（文書・言語）
CONVERTING: dict[str, str] = {}


class ProgressOut(BaseModel):
    stages: list[str]
    """工程の名前の並び"""
    current: int
    """いまの工程の番号（まだ始まっていなければ -1）"""
    done: int | None
    total: int | None
    unit: str
    """done / total の単位（「ページ」「区切り」）"""


@app.get("/api/progress/{job_id}", response_model=ProgressOut)
def get_progress(job_id: str) -> ProgressOut:
    progress = PROGRESS.get(job_id)
    if progress is None:
        raise HTTPException(404, "その変換は見つかりません。")
    return ProgressOut(**progress.snapshot())


class Estimate(BaseModel):
    """変換する前の費用の見積もり（estimate.py）。"""

    pages: int | None
    """Claude に渡すページ数（非表示のスライドは含まない）。Excel・HTML は None"""
    chars: int
    """文字数の目安（空白を除く）"""
    chars_source: Literal["embedded", "ocr", "mixed", "text"]
    """文字数の出どころ：埋め込みの文字・OCR（何ページか選んで読んだもの）・その両方・ファイルの文字"""
    ocr_sampled: int
    """OCR で読んだページ数"""
    requests: int
    """Claude を呼ぶ回数"""
    usd_low: float
    usd_high: float
    jpy_low: float
    jpy_high: float
    usd_jpy_rate: float
    by_model: dict[str, CostRange]
    """モデルごとの料金の幅（上の usd_low などは既定のモデルのもの）"""


@app.post("/api/estimate", response_model=Estimate)
async def estimate_endpoint(file: UploadFile, job_id: str | None = Form(None, max_length=64)) -> Estimate:
    """変換する前に、費用の見積もりを返す。Claude は呼ばないので料金はかからない。

    job_id を付けると、見積もり中に /api/progress で進み具合を見られる。
    """
    _, suffix, data = await read_upload(file)
    progress = Progress()
    if job_id:
        PROGRESS[job_id] = progress
    try:
        try:
            prep = await run_in_threadpool(Prepared, data, suffix)
            result = await run_in_threadpool(estimate, prep, progress)
        except Exception as e:
            raise HTTPException(422, "見積もりを出せませんでした。") from e
    finally:
        if job_id:
            PROGRESS.pop(job_id, None)
    return Estimate(**result)


class JobOut(BaseModel):
    """変換の仕事（通常の変換と、ゆっくり変換）。"""

    id: str
    source_name: str
    status: Literal["preparing", "running", "paused", "waiting", "saving", "canceling", "done", "error", "canceled"]
    total: int | None
    """Claude に頼んだ数（ページ・区切り）"""
    done: int
    """返事が来た数"""
    error: str | None
    document_id: int | None
    created_at: str
    translate_lang: str | None = None
    """翻訳の仕事なら、その言語（document_id が訳している文書）"""
    kind: Literal["convert", "translate", "speech"] = "convert"
    """変換・翻訳・音声ファイル（speech は document_id の文書の版を声にする）"""
    model: str | None = None
    """頼んだモデル（models.yaml の id。前からある仕事は null＝既定のモデル）"""
    progress: ProgressOut | None = None
    """準備中・変換中の進み具合"""
    mode: Literal["now", "batch"] = "batch"
    """now：通常の変換、batch：ゆっくり変換"""
    spent: Cost | None = None
    """ここまでに使った料金（通常の変換で、終わったページの分）"""
    limit_jpy: float | None = None
    """承知した額（円）。null なら上限なし"""
    remaining_jpy: float | None = None
    """まだのページを変換する見込みの高い方（円。終わったページの平均から）"""


def job_out(job: dict) -> JobOut:
    progress = PROGRESS.get(job["id"])
    return JobOut(
        **{k: job[k] for k in ("id", "source_name", "status", "total", "done", "error", "document_id", "created_at")},
        model=job.get("model"),
        progress=ProgressOut(**progress.snapshot()) if progress and job["status"] in ("preparing", "running") else None,
        mode=job["mode"],
        translate_lang=job["options"].get("translate", {}).get("lang"),
        kind="translate" if "translate" in job["options"] else "speech" if "speech" in job["options"] else "convert",
        spent=Cost(**cost) if job["mode"] == "now" and (cost := jobs.spent(job)) else None,
        limit_jpy=round(limit * llm.USD_JPY, 1) if (limit := job["options"].get("limit_usd")) is not None else None,
        remaining_jpy=round(high * llm.USD_JPY, 1)
        if job["mode"] == "now" and (high := jobs.remaining_estimate(job)) is not None
        else None,
    )


def launch_now_job(job_id: str) -> None:
    """通常の変換の仕事を、別のスレッドで続きから進める。進み具合は /api/progress/{job_id} で見られる。"""
    job = store.get_job(job_id)
    progress = Progress()
    PROGRESS[job_id] = progress
    # 同じファイルの変換を 2 つ同時に進めないための印（翻訳・音声の仕事は store で見る）
    digest = None
    if "translate" in job["options"]:
        progress.plan([translate.STAGE_TRANSLATE, translate.STAGE_SAVE])
    elif "speech" in job["options"]:
        progress.plan([speech.STAGE_SPEECH, speech.STAGE_SAVE])
    else:
        data = (store.job_dir(job_id) / f"input{job['suffix']}").read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        CONVERTING[digest] = job["source_name"]

    def run() -> None:
        try:
            jobs.run_now_job(job_id, progress)
        finally:
            PROGRESS.pop(job_id, None)
            if digest and CONVERTING.get(digest) == job["source_name"]:
                CONVERTING.pop(digest, None)

    threading.Thread(target=run, name=f"convert-{job_id}", daemon=True).start()


async def start_now_job(
    file: UploadFile, job_id: str, provider: str, model: str | None, allow_duplicate: bool, limit_jpy: float | None
) -> dict:
    filename, suffix, data = await read_upload(file)
    usage = new_usage(provider, model)
    digest = hashlib.sha256(data).hexdigest()
    if CONVERTING.get(digest) and not allow_duplicate:
        raise HTTPException(423, f"同じファイル（{CONVERTING[digest]}）を変換中です。")
    if store.get_job(job_id):
        raise HTTPException(409, "その番号の変換はもうあります。")
    # 承知した額（米ドル）。超えそうになったら一時停止して聞く。None なら上限なし
    options: dict = {"limit_usd": limit_jpy / llm.USD_JPY if limit_jpy is not None else None}
    store.create_job(job_id, filename, suffix, usage.model, mode="now", options=options)
    job_dir = store.job_dir(job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / f"input{suffix}").write_bytes(data)
    launch_now_job(job_id)
    return store.get_job(job_id)


@app.post("/api/convert/start", response_model=JobOut, status_code=202)
async def convert_start(
    file: UploadFile,
    job_id: str = Form(..., max_length=64),
    provider: Provider = Form("api"),
    model: str | None = Form(None, max_length=100),
    allow_duplicate: bool = Form(False),
    limit_jpy: float | None = Form(None, ge=0),
) -> JobOut:
    """変換を始める（通常の変換）。サーバーが裏で進め、ページを閉じても続く。

    進み具合は /api/progress/{job_id}、状態と保存した文書は /api/jobs/{job_id} で見る。取り消しは DELETE /api/jobs/{job_id}。
    同じ中身のファイルを変換中なら 423（allow_duplicate で、それでも変換する）。
    limit_jpy は利用者が承知した額（円）。頼んでいる途中のページも見込んで、これを超えそうになったら、次のページを頼まずに一時停止（paused）する。
    """
    return job_out(await start_now_job(file, job_id, provider, model, allow_duplicate, limit_jpy))


@app.post("/api/convert", response_model=ConvertResponse)
async def convert_file(
    file: UploadFile,
    job_id: str | None = Form(None, max_length=64),
    provider: Provider = Form("api"),
    model: str | None = Form(None, max_length=100),
    allow_duplicate: bool = Form(False),
) -> ConvertResponse:
    """変換して、終わるまで待ち、第 1 版として保存した結果を返す（/api/convert/start と同じ仕事を作る）。

    同じ中身のファイルを変換中なら 423（allow_duplicate で、それでも変換する）。
    """
    job_id = job_id or newid()
    await start_now_job(file, job_id, provider, model, allow_duplicate, None)
    while True:
        job = store.get_job(job_id)
        if job is None or (job["status"] in ("done", "error") and job_id not in PROGRESS):
            break
        await asyncio.sleep(0.1)
    if job is None or job["document_id"] is None:
        e = jobs.ERRORS.pop(job_id, None)
        if job is not None:
            store.delete_job(job_id)
        if isinstance(e, (subprocess.CalledProcessError, jobs.EmptyFileError)):
            raise HTTPException(422, jobs.now_error_message(e))
        if isinstance(e, RuntimeError):  # llm のエラー（LLMError）も含む
            raise claude_error(e) from e
        raise HTTPException(500, job["error"] if job else "変換を取り消しました。")
    document = load_document(job["document_id"])
    return ConvertResponse(document=document, cost=document.conversion_cost)


def newid() -> str:
    return f"{int(time.time() * 1000):x}-{os.urandom(4).hex()}"


async def run_job(job_id: str, filename: str, suffix: str, data: bytes, model: str) -> None:
    progress = Progress()
    PROGRESS[job_id] = progress
    try:
        await run_in_threadpool(jobs.start_job, job_id, filename, suffix, data, progress, model)
    finally:
        PROGRESS.pop(job_id, None)


@app.post("/api/jobs", response_model=JobOut, status_code=202)
async def create_job(
    file: UploadFile, job_id: str = Form(..., max_length=64), model: str | None = Form(None, max_length=100)
) -> JobOut:
    """ゆっくり変換（Batch API、料金は半分）を始める。準備をして送ったら、あとはサーバーが終わるのを待って保存する。

    終わるまで数分〜最長 24 時間かかる。ページを閉じても続く。
    """
    filename, suffix, data = await read_upload(file)
    if store.get_job(job_id):
        raise HTTPException(409, "その番号の変換はもうあります。")
    model_id = new_usage("api", model).model  # ゆっくり変換は API だけ
    if not llm.find(model_id).batch:
        raise HTTPException(400, f"{llm.find(model_id).label} ではゆっくり変換は使えません。変換の速さを「通常」にしてください。")
    store.create_job(job_id, filename, suffix, model_id)
    asyncio.create_task(run_job(job_id, filename, suffix, data, model_id))
    return job_out(store.get_job(job_id))


@app.get("/api/jobs", response_model=list[JobOut])
def list_jobs() -> list[JobOut]:
    """終わっていないゆっくり変換と、失敗したもの。終わったものは「これまでの変換」に入る。"""
    statuses = ("preparing", "running", "paused", "waiting", "saving", "canceling", "error")
    return [job_out(j) for j in store.list_jobs(statuses)]


@app.get("/api/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: str) -> JobOut:
    """ゆっくり変換 1 件。終わったものは document_id で結果を開ける。"""
    job = store.get_job(job_id)
    if job is None:
        raise HTTPException(404, "その変換は見つかりません。")
    return job_out(job)


class ResumeRequest(BaseModel):
    extra_jpy: float | None = Field(None, ge=0)
    """これから使ってよいと承知した額（円）。ここまでに使った額に足したものが、新しい承知した額になる。null なら上限なし"""


@app.post("/api/jobs/{job_id}/resume", response_model=JobOut)
def resume_job(job_id: str, req: ResumeRequest) -> JobOut:
    """一時停止・失敗した変換を続ける。途中までで保存した文書なら、残りのページを変換して新しい版にする。"""
    if store.get_job(job_id) is None:
        raise HTTPException(404, "その変換は見つかりません。")
    if not jobs.resume_now_job(job_id, req.extra_jpy / llm.USD_JPY if req.extra_jpy is not None else None):
        raise HTTPException(409, "その変換は、いまは続けられません。")
    launch_now_job(job_id)
    return job_out(store.get_job(job_id))


@app.post("/api/jobs/{job_id}/finish", response_model=JobOut | None)
async def finish_job_here(job_id: str) -> JobOut | None:
    """一時停止・失敗した変換を、終わったページまでで保存する（残りは「まだ変換していません」）。

    1 ページも終わっていなければ、何も残さずに消す（null を返す）。
    """
    job = store.get_job(job_id)
    if job is None:
        raise HTTPException(404, "その変換は見つかりません。")
    if job["mode"] != "now" or job["status"] not in ("paused", "error"):
        raise HTTPException(409, "その変換は、いまは終えられません。")
    await run_in_threadpool(jobs.finish_here, job_id)
    job = store.get_job(job_id)
    return job_out(job) if job else None


@app.delete("/api/jobs/{job_id}", status_code=204)
def delete_job(job_id: str) -> Response:
    """ゆっくり変換を取り消す（失敗したものは一覧から消す）。送ったあとに取り消しても、終わっていた分の料金はかかる。"""
    if store.get_job(job_id) is None:
        raise HTTPException(404, "その変換は見つかりません。")
    if store.get_job(job_id)["mode"] == "now":
        jobs.cancel_now_job(job_id)
    else:
        jobs.cancel_job(job_id)
    return Response(status_code=204)


@app.get("/api/documents", response_model=list[DocumentSummary])
def list_documents() -> list[DocumentSummary]:
    """これまでの変換（新しい順）。"""
    found = []
    for d in store.list_documents():
        codes = d.pop("translation_langs", [])
        found.append(DocumentSummary(**d, translation_names=translation_labels(codes)))
    return found


def translation_labels(codes: list[str]) -> list[str]:
    """翻訳の言語の名前。決まった言語（英語・中国語・やさしい日本語など）を決まった順に、そのあと名前で指定した言語"""
    fixed = [lang.label for code, lang in translate.LANGUAGES.items() if code in codes]
    custom = []
    for code in codes:
        if code not in translate.LANGUAGES:
            try:
                custom.append(translate.language_of(code).label)
            except KeyError:
                custom.append(code)
    return fixed + custom


@app.get("/api/documents/{doc_id}", response_model=DocumentDetail)
def get_document(doc_id: int) -> DocumentDetail:
    """変換結果。使う版の本文・版の一覧・チャットのやりとりを含む。"""
    return load_document(doc_id)


@app.delete("/api/documents/{doc_id}", status_code=204)
def delete_document(doc_id: int) -> Response:
    """変換結果を、すべての版・チャットのやりとりと一緒に削除する。元に戻せない。"""
    if not store.delete_document(doc_id):
        raise HTTPException(404, "その変換結果は見つかりません。")
    return Response(status_code=204)


@app.get("/api/documents/{doc_id}/original")
def download_original(doc_id: int) -> FileResponse:
    """元の入力ファイル。アップロードしたときのファイル名で返す。"""
    doc = store.get_document(doc_id)
    path = store.original_path(doc_id)
    if doc is None or not path.is_file():
        raise HTTPException(404, "元のファイルは残っていません。")
    return FileResponse(path, filename=doc["source_name"], media_type="application/octet-stream")


@app.get("/api/documents/{doc_id}/thumbnail", responses={200: {"content": {"image/png": {}}}})
def get_thumbnail(doc_id: int) -> Response:
    png = store.get_thumbnail(doc_id)
    if not png:
        raise HTTPException(404, "サムネイルはありません。")
    return Response(png, media_type="image/png", headers={"Cache-Control": "max-age=86400"})


@app.get("/api/documents/{doc_id}/pages/{number}", responses={200: {"content": {"image/jpeg": {}}}})
def get_page_image(doc_id: int, number: int) -> Response:
    """元のページの画像（JPEG）。本文と見比べて、読み取りの誤りを探すのに使う。"""
    image = store.get_page_image(doc_id, number)
    if not image:
        raise HTTPException(404, "そのページの画像はありません。")
    return Response(image, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/documents/{doc_id}/versions/{version_id}", response_model=VersionText)
def get_version(doc_id: int, version_id: int) -> VersionText:
    """ある版の本文（「使う版」を変えずに見るとき用）。"""
    version = store.get_version(doc_id, version_id)
    if version is None:
        raise HTTPException(404, "その版は見つかりません。")
    return VersionText(**version)


@app.put("/api/documents/{doc_id}/source-lang", response_model=DocumentDetail)
def set_source_lang(doc_id: int, req: SourceLangRequest) -> DocumentDetail:
    """原文の言語を直す（判定が外れたとき）。本文と区切りの行はそのまま。LLM は呼ばない。"""
    if not store.set_source_lang(doc_id, req.lang):
        raise HTTPException(404, "その変換結果は見つかりません。")
    return load_document(doc_id)


@app.put("/api/documents/{doc_id}/current-version", response_model=DocumentDetail)
def set_current_version(doc_id: int, req: CurrentVersionRequest) -> DocumentDetail:
    """どの版を使うかを選ぶ。表示・ダウンロード・次のチャットはこの版になる。"""
    if not store.set_current_version(doc_id, req.version_id):
        raise HTTPException(404, "その版は見つかりません。")
    return load_document(doc_id)


@app.post("/api/documents/{doc_id}/chat", response_model=ChatResponse)
async def chat_endpoint(doc_id: int, req: ChatRequest) -> ChatResponse:
    """指示に従って直す。書き換わったら新しい版を作り、それを「使う版」にする。

    Claude に渡す会話は、直す版に至る流れのやりとりのうち直近の数往復だけ。本文は常に版の全文を渡す。
    """
    doc = load_document(doc_id)
    version_id = req.version_id or doc.current_version_id
    base = store.get_version(doc_id, version_id)
    if base is None:
        raise HTTPException(404, "その版は見つかりません。")

    usage = new_usage(req.provider, req.model)
    history = store.recent_messages(doc_id, version_id, MAX_HISTORY_TURNS * 2)
    try:
        result = await run_in_threadpool(chat, base["text"], history, req.instruction, usage)
    except RuntimeError as e:  # llm のエラー（LLMError）も含む
        raise claude_error(e) from e

    changed = result.document != base["text"]
    cost = cost_dict(usage)
    store.record_chat(
        doc_id,
        base_version_id=version_id,
        instruction=req.instruction,
        reply=result.reply,
        cost=cost,
        new_text=result.document if changed else None,
    )
    return ChatResponse(reply=result.reply, changed=changed, document=load_document(doc_id), cost=Cost(**cost))


class ChatEstimateRequest(BaseModel):
    model: str | None = None
    version_id: int | None = None


class ChatEstimate(BaseModel):
    """チャット 1 回の料金の見積もり。high は出力がいちばん長い場合で、実際の料金はこれを超えない。"""

    model: str
    usd_low: float
    usd_high: float
    jpy_low: float
    jpy_high: float


@app.post("/api/documents/{doc_id}/chat/estimate", response_model=ChatEstimate)
def chat_estimate(doc_id: int, req: ChatEstimateRequest) -> ChatEstimate:
    """チャット 1 回の料金の見積もり（LLM は呼ばない）。本文の全文と直近のやりとりの長さから出す。"""
    doc = load_document(doc_id)
    version_id = req.version_id or doc.current_version_id
    base = store.get_version(doc_id, version_id)
    if base is None:
        raise HTTPException(404, "その版は見つかりません。")
    model = llm.find(req.model) if req.model else llm.default_model()
    if model is None:
        raise HTTPException(400, f"{req.model} は使えるモデルではありません。")
    history = store.recent_messages(doc_id, version_id, MAX_HISTORY_TURNS * 2)
    return ChatEstimate(**chat_module.estimate(base["text"], history, model))


def source_version(doc_id: int, version_id: int | None) -> dict:
    """翻訳のもとにする原文の版。翻訳の版を選んだときは 400。"""
    doc = load_document(doc_id)
    version = store.get_version(doc_id, version_id or doc.current_version_id)
    if version is None:
        raise HTTPException(404, "その版は見つかりません。")
    if version["lang"]:
        raise HTTPException(400, "翻訳のもとには、原文の版を選んでください。")
    return version


def translation_language(code: str) -> translate.Language:
    try:
        return translate.language_of(code)
    except KeyError:
        raise HTTPException(400, f"{code} は翻訳の言語として登録されていません。") from None


@app.post("/api/documents/{doc_id}/languages", response_model=LanguageNameResponse)
async def language_name(doc_id: int, req: LanguageNameRequest) -> LanguageNameResponse:
    """翻訳の先の言語を名前で指定する。前に確かめていない名前は、軽いモデルで確かめる（料金は文書に記録）。
    分かった言語は保存し、その言語タグで翻訳できるようになる。"""
    load_document(doc_id)
    key = language.normalize_name(req.name)
    if not key:
        raise HTTPException(400, "言語の名前を入力してください。")
    result = store.get_language_name(key)
    cost = None
    if result is None:
        usage = language.new_usage(new_usage(req.provider, req.model))
        try:
            found = await run_in_threadpool(language.resolve_name, key, usage)
        except RuntimeError as e:  # llm のエラー（LLMError）も含む
            raise claude_error(e) from e
        cost = cost_dict(usage)
        store.add_extra_cost(doc_id, "language_name", req.name.strip(), cost)
        if found["status"] == "known" and found["code"] not in translate.LANGUAGES:
            row = store.save_language(found["code"], found["label"], found["page"], found["slide"], found["figure"])
            translate.custom_language(row)
        result = {k: found[k] for k in ("status", "code", "candidates") if k in found}
        store.save_language_name(key, result)
    code = result.get("code")
    row = store.get_language(code) if code and code not in translate.LANGUAGES else None
    if result["status"] == "known" and code not in translate.LANGUAGES and row is None:
        result = {"status": "unknown"}
    return LanguageNameResponse(
        status=result["status"],
        code=code if result["status"] == "known" else None,
        language=CustomLanguage(**row) if row else None,
        candidates=result.get("candidates", []),
        cost=Cost(**cost) if cost else None,
        document=load_document(doc_id),
    )


@app.post("/api/documents/{doc_id}/translate/estimate", response_model=TranslateEstimate)
def translate_estimate(doc_id: int, req: TranslateEstimateRequest) -> TranslateEstimate:
    """翻訳する前に、費用の見積もりを返す。LLM は呼ばないので料金はかからない。"""
    base = source_version(doc_id, req.version_id)
    translation_language(req.lang)
    return TranslateEstimate(**translate.estimate(base["text"], req.lang))


def start_translation(doc_id: int, req: "TranslateRequest", limit_jpy: float | None) -> dict:
    """翻訳の仕事を作って、別のスレッドで進める。"""
    base = source_version(doc_id, req.version_id)
    lang = translation_language(req.lang)
    usage = new_usage(req.provider, req.model)
    # 同じ文書・同じ言語の翻訳は 1 つずつ（ボタンの連打や、別のタブからの実行）
    if store.active_translation(doc_id, req.lang):
        raise HTTPException(423, f"{lang.label}の読み上げテキストは、いま作っています。終わるまでお待ちください。")
    job_id = req.job_id or newid()
    if store.get_job(job_id):
        raise HTTPException(409, "その番号の仕事はもうあります。")
    doc = load_document(doc_id)
    options: dict = {
        "limit_usd": limit_jpy / llm.USD_JPY if limit_jpy is not None else None,
        "translate": {"doc_id": doc_id, "version_id": base["id"], "lang": req.lang},
    }
    store.create_job(job_id, f"{doc.source_name}（{lang.label}）", "", usage.model, mode="now", options=options)
    store.update_job(job_id, document_id=doc_id)
    launch_now_job(job_id)
    return store.get_job(job_id)


class TranslateStartRequest(BaseModel):
    lang: TranslateLang
    provider: Provider = "api"
    model: str | None = None
    version_id: int | None = None
    job_id: str = Field(..., max_length=64)
    limit_jpy: float | None = Field(None, ge=0)
    """承知した額（円）。頼んでいる途中の区切りも見込んで、これを超えそうになったら一時停止（paused）する"""


@app.post("/api/documents/{doc_id}/translate/start", response_model=JobOut, status_code=202)
def translate_start(doc_id: int, req: TranslateStartRequest) -> JobOut:
    """翻訳を始める。サーバーが裏で進め、ページを閉じても続く。状態は /api/jobs/{job_id} で見る。

    終わると、その言語の新しい版を作り、その言語の「使う版」にする。原文の版は変わらない。
    取り消し・ここまでで終えると、終わった区切りまでで版にする（残りは「まだ翻訳していません」）。
    """
    tr = TranslateRequest(**req.model_dump(exclude={"limit_jpy"}))
    return job_out(start_translation(doc_id, tr, req.limit_jpy))


@app.post("/api/documents/{doc_id}/translate", response_model=TranslateResponse)
async def translate_endpoint(doc_id: int, req: TranslateRequest) -> TranslateResponse:
    """原文の版を、ほかの言語（または、やさしい日本語）にする（/translate/start と同じ仕事を作り、終わるまで待つ）。

    その言語の新しい版を作り、その言語の「使う版」にする。原文の版は変わらない。
    """
    job = start_translation(doc_id, req, None)
    job_id = job["id"]
    while True:
        job = store.get_job(job_id)
        if job is None or (job["status"] in ("done", "error") and job_id not in PROGRESS):
            break
        await asyncio.sleep(0.1)
    if job is None or job["status"] != "done":
        e = jobs.ERRORS.pop(job_id, None)
        if job is not None:
            store.delete_job(job_id)
        if isinstance(e, RuntimeError):  # llm のエラー（LLMError）も含む
            raise claude_error(e) from e
        raise HTTPException(500, job["error"] if job else "翻訳を取り消しました。")
    document = load_document(doc_id)
    lang_version = next(t for t in document.translations if t.lang == req.lang)
    version = next(v for v in document.versions if v.id == lang_version.current_version_id)
    return TranslateResponse(document=document, cost=version.cost)


# ---------------------------------------------------------------- 音声ファイル


class SpeechEstimateRequest(BaseModel):
    version_id: int
    """どの版を声にするか（原文でも翻訳でも）"""
    model: str | None = None
    """音声のモデル（models.yaml の speech: true のもの）。省略すると、いちばん上のもの"""


class SpeechEstimate(BaseModel):
    """音声ファイルを作る前の、長さと料金の見積もり（speech.estimate）。"""

    chars: int
    seconds: int
    """音声の長さの見込み（秒）"""
    requests: int
    model: str
    usd_low: float
    usd_high: float
    jpy_low: float
    jpy_high: float
    usd_jpy_rate: float


class SpeechStartRequest(SpeechEstimateRequest):
    job_id: str = Field(..., max_length=64)
    limit_jpy: float | None = Field(None, ge=0)
    """承知した額（円）。頼んでいる途中の区切りも見込んで、これを超えそうになったら一時停止（paused）する"""


def speech_model(model_id: str | None) -> llm.Model:
    if model_id is None:
        found = next(iter(llm.speech_models()), None)
        if found is None:
            raise HTTPException(400, "音声ファイルを作るモデルが models.yaml にありません。")
        return found
    found = llm.find(model_id)
    if found is None or not found.speech or not found.enabled:
        raise HTTPException(400, f"{model_id} は音声ファイルを作るモデルとして登録されていません。")
    return found


def speech_version(doc_id: int, version_id: int) -> tuple[DocumentDetail, dict]:
    doc = load_document(doc_id)
    version = store.get_version(doc_id, version_id)
    if version is None:
        raise HTTPException(404, "その版は見つかりません。")
    return doc, version


@app.post("/api/documents/{doc_id}/speech/estimate", response_model=SpeechEstimate)
def speech_estimate(doc_id: int, req: SpeechEstimateRequest) -> SpeechEstimate:
    """版を声にする前に、音声の長さと料金の見積もりを返す。LLM は呼ばないので料金はかからない。"""
    doc, version = speech_version(doc_id, req.version_id)
    model = speech_model(req.model)
    return SpeechEstimate(**speech.estimate(version["text"], version["lang"] or doc.source_lang, model))


@app.post("/api/documents/{doc_id}/speech/start", response_model=JobOut, status_code=202)
def speech_start(doc_id: int, req: SpeechStartRequest) -> JobOut:
    """版を声にして、音声ファイル（MP3）を作り始める。サーバーが裏で進め、ページを閉じても続く。状態は /api/jobs/{job_id} で見る。

    取り消し・ここまでで終えると、終わった区切りまでで音声ファイルにする。残りは /api/jobs/{job_id}/resume で作る。
    """
    doc, version = speech_version(doc_id, req.version_id)
    model = speech_model(req.model)
    if not llm.has_key(model.provider):
        label = llm.PROVIDER_LABELS.get(model.provider, model.provider)
        raise HTTPException(400, f"音声ファイルを作るには、{label}の API キーが必要です。設定で入れてください。")
    for job in store.speech_jobs(doc_id):
        if job["options"]["speech"]["version_id"] != version["id"]:
            continue
        if job["status"] == "done":
            raise HTTPException(409, "この版の音声ファイルは途中まで作ってあります。「残りの音声ファイル作成」で続けてください。")
        raise HTTPException(423, "この版の音声ファイルは、いま作っています。終わるまでお待ちください。")
    if store.get_job(req.job_id):
        raise HTTPException(409, "その番号の仕事はもうあります。")
    options = {
        "limit_usd": req.limit_jpy / llm.USD_JPY if req.limit_jpy is not None else None,
        "speech": {"doc_id": doc_id, "version_id": version["id"]},
    }
    store.create_job(req.job_id, f"{doc.source_name}（音声）", "", model.id, mode="now", options=options)
    store.update_job(req.job_id, document_id=doc_id)
    launch_now_job(req.job_id)
    return job_out(store.get_job(req.job_id))


@app.get("/api/documents/{doc_id}/audio/{version_id}", responses={200: {"content": {"audio/mpeg": {}}}})
def download_audio(doc_id: int, version_id: int) -> FileResponse:
    """版の音声ファイル（MP3）。"""
    doc = store.get_document(doc_id)
    path = store.audio_path(doc_id, version_id)
    if doc is None or not path.is_file():
        raise HTTPException(404, "その版の音声ファイルはありません。")
    return FileResponse(path, filename=f"{Path(doc['filename']).stem}.mp3", media_type="audio/mpeg")


@app.put("/api/documents/{doc_id}/pages/{number}/text", response_model=DocumentDetail)
def edit_page(doc_id: int, number: int, req: PageEditRequest) -> DocumentDetail:
    """1 ページ分の本文を手で直す。区切りの行はそのまま残し、中身だけを差し替える。

    番号 0 は最初の区切りの行より前の部分（区切りのない文書では全文）。
    変わったときだけ新しい版を作り、それを「使う版」にする。LLM は呼ばない。
    """
    doc = load_document(doc_id)
    version_id = req.version_id or doc.current_version_id
    base = store.get_version(doc_id, version_id)
    if base is None:
        raise HTTPException(404, "その版は見つかりません。")
    try:
        new_text = pages.replace_page(base["text"], number, req.text)
    except pages.PageNotFound:
        raise HTTPException(404, "そのページは見つかりません。") from None
    except pages.BadPageText as e:
        raise HTTPException(400, str(e)) from None
    if new_text != base["text"]:
        where = f"{number}{doc.page_unit}目" if number else "はじめの部分"
        store.record_edit(doc_id, version_id, where, new_text)
    return load_document(doc_id)


# /api のどれにも当てはまらないものは画面のファイルとして探す。API より後に置くこと。
if STATIC_DIR:
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="frontend")
