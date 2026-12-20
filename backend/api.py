"""情報保障アプリの API サーバー。

変換した結果は保存しておき（store.py）、あとから開き直したり、チャットで直したりできる。
チャットで書き換わるたびに新しい版を作り、どの版を使うかは利用者が選べる。
"""

import asyncio
import os
import subprocess
import time
import unicodedata
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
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
from chat import MAX_HISTORY_TURNS, chat
import llm
from llm import Usage
from estimate import estimate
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
    jobs.recover_jobs()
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


class VersionInfo(BaseModel):
    id: int
    number: int
    origin: Literal["convert", "chat", "edit"]
    instruction: str | None
    """チャットで修正したときの指示。手で修正したときは直したページ（「3ページ目」など）"""
    parent_number: int | None
    """どの版をもとに直したか"""
    chars: int
    """文字数（空白と改行を除く。見積もりの文字数と同じ数え方）"""
    created_at: str


class MessageOut(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    content: str
    base_version: int | None
    """どの版に対するやりとりか"""
    created_version: int | None
    """この返事で作った版（書き換えがなければ null）"""
    cost: Cost | None
    created_at: str


class DocumentDetail(DocumentSummary):
    conversion_cost: Cost
    chat_usd: float
    chat_jpy: float
    current_version_id: int
    text: str
    """使う版の本文"""
    versions: list[VersionInfo]
    messages: list[MessageOut]
    page_images: list[int]
    """元のページの画像がある番号（本文の「3ページ目」「5枚目」と同じ番号）"""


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
    instruction: str = Field(min_length=1, max_length=2000)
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
    number: int
    text: str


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
    return DocumentDetail(**doc)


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


@app.get("/api/config", response_model=Config)
def get_config() -> Config:
    return Config(
        models=[ModelOut(id=m.id, label=m.label, provider=m.provider, batch=m.batch) for m in llm.selectable_models()],
        keys_editable=llm.keys_editable(),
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


class CostRange(BaseModel):
    usd_low: float
    usd_high: float
    jpy_low: float
    jpy_high: float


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


@app.post("/api/convert", response_model=ConvertResponse)
async def convert_file(
    file: UploadFile,
    job_id: str | None = Form(None, max_length=64),
    provider: Provider = Form("api"),
    model: str | None = Form(None, max_length=100),
) -> ConvertResponse:
    """変換して、第 1 版として保存する。job_id を付けると、変換中に /api/progress で進み具合を見られる。"""
    filename, suffix, data = await read_upload(file)
    usage = new_usage(provider, model)
    started = time.time()
    progress = Progress()
    if job_id:
        PROGRESS[job_id] = progress
    try:
        return await convert_and_save(filename, suffix, data, progress, started, usage)
    finally:
        if job_id:
            PROGRESS.pop(job_id, None)


async def convert_and_save(
    filename: str, suffix: str, data: bytes, progress: Progress, started: float, usage: Usage
) -> ConvertResponse:
    # サムネイル・見積もりで作った PDF・ページの画像・OCR の結果があれば、それを使う（同じ中身のファイルなら）
    prep = await run_in_threadpool(Prepared, data, suffix)
    try:
        sections = await run_in_threadpool(convert, prep.input, usage, progress, prep)
    except subprocess.CalledProcessError as e:
        raise HTTPException(422, "ファイルを読み込めませんでした。壊れていないか確認してください。") from e
    except RuntimeError as e:  # llm のエラー（LLMError）も含む
        raise claude_error(e) from e
    if not sections:
        raise HTTPException(422, "ファイルの中に読み取れる内容がありませんでした。")
    progress.start(STAGE_SAVE)
    doc_id = await run_in_threadpool(jobs.save_document, filename, suffix, data, sections, usage, prep, started)
    cost = cost_dict(usage)
    return ConvertResponse(document=load_document(doc_id), cost=Cost(**cost))


class JobOut(BaseModel):
    """ゆっくり変換（Batch API）の仕事。"""

    id: str
    source_name: str
    status: Literal["preparing", "waiting", "saving", "done", "error", "canceled"]
    total: int | None
    """Claude に頼んだ数（ページ・区切り）"""
    done: int
    """返事が来た数"""
    error: str | None
    document_id: int | None
    created_at: str
    model: str | None = None
    """頼んだモデル（models.yaml の id。前からある仕事は null＝既定のモデル）"""
    progress: ProgressOut | None = None
    """準備中の進み具合"""


def job_out(job: dict) -> JobOut:
    progress = PROGRESS.get(job["id"])
    return JobOut(
        **{k: job[k] for k in ("id", "source_name", "status", "total", "done", "error", "document_id", "created_at")},
        model=job.get("model"),
        progress=ProgressOut(**progress.snapshot()) if progress and job["status"] == "preparing" else None,
    )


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
    return [job_out(j) for j in store.list_jobs(("preparing", "waiting", "saving", "error"))]


@app.get("/api/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: str) -> JobOut:
    """ゆっくり変換 1 件。終わったものは document_id で結果を開ける。"""
    job = store.get_job(job_id)
    if job is None:
        raise HTTPException(404, "その変換は見つかりません。")
    return job_out(job)


@app.delete("/api/jobs/{job_id}", status_code=204)
def delete_job(job_id: str) -> Response:
    """ゆっくり変換を取り消す（失敗したものは一覧から消す）。送ったあとに取り消しても、終わっていた分の料金はかかる。"""
    if store.get_job(job_id) is None:
        raise HTTPException(404, "その変換は見つかりません。")
    jobs.cancel_job(job_id)
    return Response(status_code=204)


@app.get("/api/documents", response_model=list[DocumentSummary])
def list_documents() -> list[DocumentSummary]:
    """これまでの変換（新しい順）。"""
    return [DocumentSummary(**d) for d in store.list_documents()]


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
