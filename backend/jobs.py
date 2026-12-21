"""変換の仕事。通常の変換（mode: now）と、ゆっくり変換（mode: batch）。

通常の変換の流れ（run_now_job）:
1. 準備（PDF にする・ページを画像にする・OCR）をして、組み立てに要るものを data/jobs/<番号>/ に残す。
2. ページ（区切り）ごとに LLM に頼み、終わるたびに結果と使用量を results/<番号>.json に残す。
   ページを閉じても、サーバーで続く。サーバーを再起動したら、残っているページは飛ばして続きから。
3. 頼んでいる途中のページも見込んで、承知した額（options の limit_usd）を超えそうになったら、次のページを頼まずに一時停止（paused）する。
   利用者が「続ける」（承知した額を上げて resume_now_job）か「ここまでで終える」（finish_here）を選ぶ。
4. 全部終わったら（取り消したとき・ここまでで終えたときは、そこまでで）組み立てて、文書として保存する。
   途中までで保存したものは data/jobs/<番号>/ を残し、あとで「残りのページの変換」で続けられる。
   残りが終わったら、途中までの版の「まだ変換していません」を差し替えた新しい版（origin: rest）を作る。

翻訳も同じ仕組みで進める（options の translate に文書・原文の版・言語）。区切り（長いページはその一部）ごとに頼み、
終わったら、その言語の版として保存する。訳せていない区切りには「まだ翻訳していません」を入れる。

音声ファイルも同じ仕組みで作る（options の speech に文書・版）。区切りごとに声にして MP3 で残し、終わったら（途中で
終えたときは、終わった区切りまでで）つないで、その版の音声ファイルにする。残りは、同じ仕事を続けて作り直す。

ゆっくり変換（LLM の Batch API）。料金は半分だが、終わるまで数分〜最長 24 時間かかる。

流れ:
1. start_job: 準備（PDF にする・ページを画像にする・OCR）をして、Claude への頼みごとをまとめて送る。
   組み立てに要るもの（Plan の meta・元のページの画像・頼みごと）は data/jobs/<番号>/ に残す。
2. poll_jobs: サーバーが定期的に Batch の状態を確かめ、終わっていたら finish_job で文書として保存する。
   ページを閉じても、サーバーを再起動しても、送ったものは続きから受け取れる。

すぐ返事を待つ変換と同じ Plan / assemble を使うので、出来上がる本文は同じ形になる。
"""

import json
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import language
import speech
import store
import llm
import translate
from llm import CreditError, MissingKeyError, Usage
from pipeline import (
    PARALLEL_REQUESTS,
    STAGE_CLAUDE,
    STAGE_SAVE,
    Plan,
    Prepared,
    Progress,
    Section,
    make_plan,
    assemble,
    strip_no_page_number,
    thumbnail,
    to_text,
)



# ---------------------------------------------------------------- 保存（すぐ返事を待つ変換と共通）


def save_document(
    filename: str,
    suffix: str,
    data: bytes,
    sections: list[Section],
    usage: Usage,
    prep: Prepared,
    started: float,
) -> int:
    """変換結果を第 1 版として保存し、元のファイルも残す。文書の番号を返す。

    started は変換を始めた時刻（time.time()）。ここまでの時間を変換時間として記録する。
    """
    text = to_text(sections)
    source_lang, lang_cost = detect_language(text, usage)
    if source_lang in ("en", "zh-Hans"):  # 英語・中国語の文書は、区切りの行もその言語の形にする
        text = translate.relabel(text, source_lang)
    # 一覧に出すサムネイル。作れなくても変換結果は保存する。
    try:
        thumb = thumbnail(prep)
    except Exception:
        thumb = None
    doc_id = store.create_document(
        source_name=filename,
        filename=f"{Path(filename).stem}.txt",
        pages=thumb[1] if thumb else None,
        page_unit="枚" if suffix == ".pptx" else "ページ",
        thumbnail=thumb[0] if thumb else None,
        conversion_cost=usage.to_dict(),
        text=text,
        page_images={s.number: s.image for s in sections if s.number is not None and s.image},
        conversion_seconds=round(time.time() - started, 1),
        source_lang=source_lang,
        lang_cost=lang_cost,
    )
    # 後で見比べたり変換し直したりできるよう、元のファイルも残す
    store.save_original(doc_id, data)
    return doc_id


def detect_language(text: str, usage: Usage) -> tuple[str | None, dict | None]:
    """原文の言語を、変換と同じ会社の軽いモデルで判定する。失敗しても変換結果は保存する（言語は推定にまかせる）。"""
    lang_usage = language.new_usage(usage)
    try:
        lang = language.detect(text, lang_usage)
    except Exception as e:  # 判定は変換のおまけ。失敗したら推定にまかせる
        print(f"原文の言語の判定に失敗: {e!r}", file=sys.stderr)
        lang = None
    return lang, (lang_usage.to_dict() if lang_usage.requests else None)


# ---------------------------------------------------------------- Plan を残す・読み戻す


def save_plan(job_dir: Path, plan: Plan) -> None:
    (job_dir / "previews").mkdir(parents=True, exist_ok=True)
    for i, image in enumerate(plan.previews):
        (job_dir / "previews" / f"{i:05d}.jpg").write_bytes(image)
    (job_dir / "plan.json").write_text(
        json.dumps(
            {
                "kind": plan.kind,
                "meta": plan.meta,
                "previews": len(plan.previews),
                # 返事が来なかった分を、すぐ返事を待つ呼び方で頼み直すのに使う
                "requests": [{"name": r.name, "system": r.system, "content": r.content} for r in plan.requests],
            },
            ensure_ascii=False,
        )
    )


def load_plan(job_dir: Path) -> Plan:
    data = json.loads((job_dir / "plan.json").read_text())
    return Plan(
        kind=data["kind"],
        meta=data["meta"],
        requests=[llm.Request(r["name"], r["system"], r["content"]) for r in data["requests"]],
        previews=[(job_dir / "previews" / f"{i:05d}.jpg").read_bytes() for i in range(data["previews"])],
    )


# ---------------------------------------------------------------- Batch API


def collect(batch_id: str, plan: Plan, usage: Usage) -> list[str]:
    """Batch の結果を、頼んだ順の文章にする。失敗・断られた分は、すぐ返事を待つ呼び方で頼み直す（そこは通常の料金）。"""
    texts = llm.batch_results(batch_id, plan.requests, usage, model=usage.model)
    for i, text in enumerate(texts):
        if text is None:
            r = plan.requests[i]
            print(f"ゆっくり変換: {r.name} を頼み直します", file=sys.stderr)
            texts[i] = llm.call(r.system, r.content, r.name, usage)
    return [t or "" for t in texts]


# ---------------------------------------------------------------- 仕事の流れ


def start_job(job_id: str, filename: str, suffix: str, data: bytes, progress: Progress, model: str) -> None:
    """準備をして Batch に送る。スレッドで呼ぶ。失敗したら仕事を error にする。"""
    job_dir = store.job_dir(job_id)
    try:
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / f"input{suffix}").write_bytes(data)
        prep = Prepared(data, suffix)
        plan = make_plan(prep, progress, model)
        save_plan(job_dir, plan)
        # 準備のあいだに取り消されていたら送らない
        job = store.get_job(job_id)
        if job is None or job["status"] != "preparing":
            return
        progress.start(STAGE_CLAUDE, len(plan.requests), "ページ" if plan.kind == "visual" else "区切り")
        batch_id = llm.submit_batch(plan.requests, model=model)
        store.update_job(job_id, status="waiting", batch_id=batch_id, total=len(plan.requests), done=0)
    except Exception as e:  # 画面には原因の分かる文を出す
        print(f"ゆっくり変換の準備に失敗: {e!r}", file=sys.stderr)
        store.update_job(job_id, status="error", error=job_error_message(e))


def job_error_message(e: Exception) -> str:
    # api.claude_error と同じ判定（循環 import を避けるため、ここでは文だけ作る）
    if isinstance(e, (MissingKeyError, llm.KeyRejectedError, llm.RateLimitError, llm.UnavailableError)):
        return str(e)
    if isinstance(e, CreditError):
        return f"{e}そのあと、もう一度変換してください。"
    return f"準備に失敗しました（{type(e).__name__}）。もう一度変換してください。"


def poll_jobs() -> list[str]:
    """待っている仕事の状態を確かめ、終わったものを保存する。保存した仕事の番号を返す。スレッドで呼ぶ。"""
    finished = []
    for job in store.list_jobs(("waiting",)):
        try:
            status = llm.batch_status(job["batch_id"], model=job["model"])
        except Exception as e:
            print(f"ゆっくり変換の確認に失敗: {e!r}", file=sys.stderr)
            continue
        done = status.done
        if not status.ended:
            if done != job["done"]:
                store.update_job(job["id"], done=done)
            continue
        store.update_job(job["id"], status="saving", done=done)
        try:
            finish_job(job)
            finished.append(job["id"])
        except Exception as e:
            print(f"ゆっくり変換の保存に失敗: {e!r}", file=sys.stderr)
            store.update_job(job["id"], status="error", error=f"結果の保存に失敗しました（{type(e).__name__}）。")
    return finished


def finish_job(job: dict) -> None:
    job_dir = store.job_dir(job["id"])
    plan = load_plan(job_dir)
    usage = Usage(batch=True, model=job["model"] or llm.default_model().id)
    texts = collect(job["batch_id"], plan, usage)
    sections = assemble(plan, texts)
    data = (job_dir / f"input{job['suffix']}").read_bytes()
    # ゆっくり変換は、送ってから保存までの時間を変換時間とする
    started = datetime.fromisoformat(job["created_at"]).timestamp()
    doc_id = save_document(
        job["source_name"], job["suffix"], data, sections, usage, Prepared(data, job["suffix"]), started
    )
    store.update_job(job["id"], status="done", document_id=doc_id)
    shutil.rmtree(job_dir, ignore_errors=True)


def cancel_job(job_id: str) -> None:
    """取り消す。送ったあとなら Batch も取り消す（終わっていた分の料金はかかる）。"""
    job = store.get_job(job_id)
    if job is None:
        return
    if job["status"] == "waiting" and job["batch_id"]:
        try:
            llm.cancel_batch(job["batch_id"], model=job["model"])
        except Exception as e:
            print(f"ゆっくり変換の取り消しに失敗: {e!r}", file=sys.stderr)
    store.delete_job(job_id)


def recover_jobs() -> list[str]:
    """サーバーの起動時に呼ぶ。続きから進める通常の変換の仕事の番号を返す（呼ぶ側がスレッドで run_now_job を動かす）。

    ゆっくり変換で、準備の途中で止まったものは、続けられないので error にする。
    """
    resume = []
    for job in store.list_jobs(("preparing", "running", "saving", "canceling")):
        if job["mode"] == "now":
            resume.append(job["id"])
        elif job["status"] == "preparing":
            store.update_job(job["id"], status="error", error="準備の途中でサーバーが止まりました。もう一度変換してください。")
        else:
            # 保存の途中で止まったものは、もう一度確かめ直して保存する
            store.update_job(job["id"], status="waiting")
    return resume



# ---------------------------------------------------------------- 通常の変換（すぐ返事を待つ呼び方）

# その場かぎりの失敗（混雑・一時的に使えない・通信の途切れ）は、少し待ってやり直す（秒）
RETRY_WAITS = (5, 15)
# 続けても同じ失敗になるもの。すぐ止める
FATAL_ERRORS = (MissingKeyError, llm.KeyRejectedError, CreditError, llm.BudgetError)
# 取り消したときなど、まだ変換していないページに入れる文
NOT_CONVERTED = "（このページはまだ変換していません）"
# 翻訳で、まだ訳していない区切りに入れる文
NOT_TRANSLATED = "（ここはまだ翻訳していません）"
# 承知した額を超えそうかを見込むときに使う、直近のページの数（この中の高い方を 1 ページの料金とみる）
RECENT_PAGES = 4
# 残りの見込みの幅（終わったページの平均より多めに見る。estimate.HIGH_FACTOR と同じ）
ESTIMATE_HIGH_FACTOR = 1.3
# 変換中に起きた失敗（API が状態コードを選ぶのに使う）。仕事の番号 → 例外
ERRORS: dict[str, Exception] = {}


def result_path(job_dir: Path, i: int) -> Path:
    return job_dir / "results" / f"{i:05d}.json"


def write_result(job_dir: Path, i: int, result: dict) -> None:
    """区切りの結果を書く。別の名前に書いてから置き換えるので、読む側が書きかけ（空のファイル）を見ることはない。"""
    path = result_path(job_dir, i)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False))
    tmp.replace(path)


def job_usage(job: dict) -> Usage:
    """仕事のモデルと呼び方で、使用量を数える入れ物を作る。"""
    usage = Usage(model=job["model"] or llm.default_model().id)
    return usage


def results(job_dir: Path, n: int) -> list[dict | None]:
    """ページごとの結果（{"text", "usage"}）。まだのページは None。"""
    return [json.loads(p.read_text()) if (p := result_path(job_dir, i)).exists() else None for i in range(n)]


def spent(job: dict) -> dict | None:
    """ここまでに使った料金（終わったページの分）。準備が終わっていなければ None。"""
    job_dir = store.job_dir(job["id"])
    if not (job_dir / "results").exists():
        return None
    usage = job_usage(job)
    for path in (job_dir / "results").glob("*.json"):
        usage.absorb(json.loads(path.read_text())["usage"])
    return usage.to_dict()


def call_with_retry(request: llm.Request, usage: Usage, stop: threading.Event, speak: bool = False):
    """1 ページ分を頼む。その場かぎりの失敗なら、RETRY_WAITS だけ待ってやり直す。

    speak が真なら、声にする（返すのは PCM と標本化周波数）。偽なら文章を返す。
    """
    for wait in (*RETRY_WAITS, None):
        try:
            if speak:
                return llm.speak(request.content[0]["text"], request.name, usage)
            return llm.call(request.system, request.content, request.name, usage)
        except FATAL_ERRORS:
            raise
        except Exception as e:
            if wait is None or stop.is_set():
                raise
            print(f"{request.name} の変換に失敗したので、{wait} 秒後にやり直します: {e!r}", file=sys.stderr)
            stop.wait(wait)
    raise AssertionError("ここには来ない")


def canceling(job_id: str) -> bool:
    job = store.get_job(job_id)
    return job is None or job["status"] == "canceling"


def run_now_job(job_id: str, progress: Progress) -> int | None:
    """通常の変換の仕事を、続きから最後まで進める。スレッドで呼ぶ。保存した文書の番号を返す。

    失敗したら仕事を error にする（終わったページの結果は残る）。取り消されたら、終わったページだけで保存する。
    """
    job = store.get_job(job_id)
    job_dir = store.job_dir(job_id)
    ERRORS.pop(job_id, None)
    try:
        if not (job_dir / "plan.json").exists():
            store.update_job(job_id, status="preparing")
            if "translate" in job["options"]:
                plan = translation_plan(job["options"]["translate"])
            elif "speech" in job["options"]:
                plan = speech_plan(job["options"]["speech"])
            else:
                data = (job_dir / f"input{job['suffix']}").read_bytes()
                plan = make_plan(Prepared(data, job["suffix"]), progress, job["model"])
                if not plan.requests:
                    raise EmptyFileError("ファイルの中に読み取れる内容がありませんでした。")
            job_dir.mkdir(parents=True, exist_ok=True)
            save_plan(job_dir, plan)
        if canceling(job_id) and not (job_dir / "results").exists():
            store.delete_job(job_id)  # 準備のあいだに取り消された。まだ何も頼んでいない
            return None
        plan = load_plan(job_dir)
        (job_dir / "results").mkdir(exist_ok=True)
        n = len(plan.requests)
        done = sum(r is not None for r in results(job_dir, n))
        if not canceling(job_id):
            store.update_job(job_id, status="running", total=n, done=done)
        if plan.kind == "translate":
            progress.start(translate.STAGE_TRANSLATE, n, "区切り")
        elif plan.kind == "speech":
            progress.start(speech.STAGE_SPEECH, n, "区切り")
        else:
            progress.start(STAGE_CLAUDE, n, "ページ" if plan.kind == "visual" else "区切り")
        progress.set_done(done)
        stop = threading.Event()
        lock = threading.Lock()
        limit = job["options"].get("limit_usd")
        done_costs = [r["usage"]["usd"] for r in results(job_dir, n) if r]
        state = {"spent": sum(done_costs), "paused": False, "running": 0, "recent": done_costs[-RECENT_PAGES:]}

        def over_limit() -> bool:
            """次のページを頼むと承知した額を超えそうか。lock の中で呼ぶ。

            使った額に、頼んでいる途中のページと次のページの分を足して見込む。1 ページの分は、直近のページの料金の
            高い方（途中から高いページが続いても、超え方を小さくするため）。まだ 1 ページも終わっていなければ、使った額だけで見る。
            """
            if limit is None:
                return False
            page = max(state["recent"], default=0.0)
            return state["spent"] + (state["running"] + 1) * page > limit or state["spent"] >= limit

        def work(i: int) -> None:
            if stop.is_set() or canceling(job_id):
                stop.set()
                return
            with lock:
                # 承知した額を超えそうなら、次のページは頼まない（頼んでいる途中のものは待つ）
                if over_limit():
                    state["paused"] = True
                    stop.set()
                    return
                state["running"] += 1
            usage = job_usage(job)
            try:
                if plan.kind == "speech":
                    pcm, rate = call_with_retry(plan.requests[i], usage, stop, speak=True)
                    # 音声を先に置き、結果（.json）は最後に書く（.json があれば、その区切りは終わったとみなす）
                    result_path(job_dir, i).with_suffix(".mp3").write_bytes(speech.to_mp3(pcm, rate))
                    result = {"usage": usage.to_dict(), "seconds": round(len(pcm) / 2 / rate, 2), "rate": rate}
                else:
                    result = {"text": call_with_retry(plan.requests[i], usage, stop), "usage": usage.to_dict()}
                write_result(job_dir, i, result)
            except BaseException:
                with lock:
                    state["running"] -= 1
                raise
            progress.advance()
            with lock:
                # 途中の数を減らすのと、使った額に足すのは同時に（間で見込むと、そのページの分を数え漏らす）
                state["running"] -= 1
                state["spent"] += usage.usd
                state["recent"] = (state["recent"] + [usage.usd])[-RECENT_PAGES:]
                if not canceling(job_id):
                    store.update_job(job_id, done=progress.snapshot()["done"])

        pending = [i for i in range(n) if not result_path(job_dir, i).exists()]
        failure: Exception | None = None
        with ThreadPoolExecutor(max_workers=PARALLEL_REQUESTS) as pool:
            for future in [pool.submit(work, i) for i in pending]:
                try:
                    future.result()
                except Exception as e:
                    stop.set()  # まだ頼んでいないページは頼まない（頼んでいる途中のものは待つ）
                    failure = failure or e
        if canceling(job_id):
            return finish_now_job(job_id, plan, progress)
        if failure is not None:
            raise failure
        if state["paused"] and not all(results(job_dir, n)):
            store.update_job(job_id, status="paused")
            return None
        return finish_now_job(job_id, plan, progress)
    except Exception as e:  # 画面には原因の分かる文を出す。終わったページの結果は残す
        print(f"変換・翻訳に失敗: {e!r}", file=sys.stderr)
        ERRORS[job_id] = e
        if store.get_job(job_id) is not None:
            store.update_job(job_id, status="error", error=now_error_message(e))
        return None


class EmptyFileError(ValueError):
    """読み取れる内容がない。"""


def now_error_message(e: Exception) -> str:
    if isinstance(e, subprocess.CalledProcessError):
        return "ファイルを読み込めませんでした。壊れていないか確認してください。"
    if isinstance(e, (EmptyFileError, llm.LLMError)):
        return str(e)
    return f"変換に失敗しました（{type(e).__name__}）。もう一度変換してください。"


def finish_now_job(job_id: str, plan: Plan, progress: Progress) -> int | None:
    """終わったページを組み立てて保存する。1 ページも終わっていなければ（取り消したとき）、何も残さない。"""
    job = store.get_job(job_id)
    job_dir = store.job_dir(job_id)
    found = results(job_dir, len(plan.requests))
    if plan.kind == "speech":
        return finish_speech(job, plan, found, progress)
    if job["options"].get("version_id"):
        return finish_rest(job, plan, found, progress)
    if plan.kind == "translate":
        return finish_translation(job, plan, found, progress)
    if not any(found):
        store.delete_job(job_id)
        return None
    progress.start(STAGE_SAVE)
    store.update_job(job_id, status="saving")
    usage = job_usage(job)
    for r in found:
        if r:
            usage.absorb(r["usage"])
    texts = [r["text"] if r else NOT_CONVERTED for r in found]
    sections = assemble(plan, texts)
    data = (job_dir / f"input{job['suffix']}").read_bytes()
    started = datetime.fromisoformat(job["created_at"]).timestamp()
    doc_id = save_document(
        job["source_name"], job["suffix"], data, sections, usage, Prepared(data, job["suffix"]), started
    )
    if all(found):
        store.update_job(job_id, status="done", document_id=doc_id)
        shutil.rmtree(job_dir, ignore_errors=True)
    else:
        # 途中までのものは、残りを変換できるように data/jobs/<番号>/ を残し、どの版のどこを埋めるかを覚える
        options = {
            **job["options"],
            "version_id": store.get_document(doc_id)["current_version_id"],
            "missing": [i for i, r in enumerate(found) if r is None],
        }
        store.update_job(job_id, status="done", document_id=doc_id, done=sum(r is not None for r in found), options=json.dumps(options))
    return doc_id


def finish_rest(job: dict, plan: Plan, found: list[dict | None], progress: Progress) -> int | None:
    """「残りのページの変換」の仕上げ。途中までの版の「まだ変換していません」を、順に新しい結果で差し替えた版を作る。

    途中で止めたとき（取り消し・ここまでで終える）は、終わった分だけ差し替える。1 ページも増えていなければ何もしない。
    """
    job_id, doc_id = job["id"], job["document_id"]
    missing = job["options"]["missing"]
    if not any(found[i] for i in missing):
        store.update_job(job_id, status="done")
        return doc_id
    progress.start(STAGE_SAVE)
    store.update_job(job_id, status="saving")
    base = store.get_version(doc_id, job["options"]["version_id"])
    translating = plan.kind == "translate"
    mark = NOT_TRANSLATED if translating else NOT_CONVERTED
    parts = base["text"].split(mark)
    usage = job_usage(job)
    text = parts[0]
    for i, rest in zip(missing, parts[1:]):
        r = found[i]
        if r:
            usage.absorb(r["usage"])
        text += (result_text(plan, r["text"]) if r else mark) + rest
    for extra in parts[len(missing) + 1 :]:  # 数が合わないとき（ふつうはない）は、そのまま残す
        text += mark + extra
    unit = "ページ" if plan.kind == "visual" else "区切り"
    filled = [i for i in missing if found[i]]
    if translating:
        # 翻訳の残りの料金は、その版に付ける（翻訳の料金の内訳に出る）
        version_id = store.record_rest(doc_id, base["id"], text, f"{len(filled)}{unit}", usage.to_dict())
    else:
        version_id = store.record_rest(doc_id, base["id"], text, f"{len(filled)}{unit}")
        store.add_extra_cost(doc_id, "convert_rest", f"残りの{len(filled)}{unit}の変換", usage.to_dict())
    still = [i for i in missing if not found[i]]
    if still:
        options = {**job["options"], "version_id": version_id, "missing": still}
        store.update_job(job_id, status="done", done=len(found) - len(still), options=json.dumps(options))
    else:
        store.update_job(job_id, status="done", done=len(found))
        shutil.rmtree(store.job_dir(job_id), ignore_errors=True)
    return doc_id


def result_text(plan: Plan, text: str) -> str:
    """LLM の返事を、本文に入れる形にする。"""
    if plan.kind == "visual":
        return strip_no_page_number(text)
    if plan.kind == "translate":
        return translate.clean(text)
    return text


def translation_plan(spec: dict) -> Plan:
    """翻訳の頼みごと。原文の版の本文を区切り（長いものは、その一部）に分ける。区切りの行は meta に残す。"""
    base = store.get_version(spec["doc_id"], spec["version_id"])
    if base is None:
        raise EmptyFileError("翻訳のもとの版が見つかりません。")
    lang = translate.language_of(spec["lang"])
    parts = translate.split_source(base["text"], lang)
    system = translate.system_prompt(lang)
    requests = [
        llm.Request(f"{lang.code}_{i:04d}_{j}", system, [{"type": "text", "text": chunk}])
        for i, part in enumerate(parts)
        for j, chunk in enumerate(part.chunks)
    ]
    return Plan(kind="translate", requests=requests, meta={"parts": [[p.label, len(p.chunks)] for p in parts]})


def finish_translation(job: dict, plan: Plan, found: list[dict | None], progress: Progress) -> int | None:
    """翻訳を、その言語の版として保存する。1 つも終わっていなければ（取り消したとき）、何も残さない。

    途中までのものは、訳せていない区切りに「まだ翻訳していません」を入れて保存し、data/jobs/<番号>/ を残す。
    """
    job_id, spec = job["id"], job["options"]["translate"]
    if plan.requests and not any(found):
        store.delete_job(job_id)
        return None
    progress.start(translate.STAGE_SAVE)
    store.update_job(job_id, status="saving")
    usage = job_usage(job)
    texts = iter(result_text(plan, r["text"]) if r else NOT_TRANSLATED for r in found)
    parts, grouped = [], []
    for label, count in plan.meta["parts"]:
        parts.append(translate.Part(label, [""] * count))
        grouped.append([next(texts) for _ in range(count)])
    for r in found:
        if r:
            usage.absorb(r["usage"])
    text = translate.to_text(parts, grouped)
    version_id = store.record_translation(spec["doc_id"], spec["version_id"], spec["lang"], text, usage.to_dict())
    if all(found):
        store.update_job(job_id, status="done", done=len(found))
        shutil.rmtree(store.job_dir(job_id), ignore_errors=True)
    else:
        options = {**job["options"], "version_id": version_id, "missing": [i for i, r in enumerate(found) if r is None]}
        store.update_job(job_id, status="done", done=sum(r is not None for r in found), options=json.dumps(options))
    return spec["doc_id"]


def speech_plan(spec: dict) -> Plan:
    """音声の頼みごと。版の本文を区切り（長いものは、その一部）に分ける。"""
    base = store.get_version(spec["doc_id"], spec["version_id"])
    if base is None:
        raise EmptyFileError("音声にする版が見つかりません。")
    chunks = speech.split(base["text"])
    if not chunks:
        raise EmptyFileError("音声にする本文がありません。")
    requests = [llm.Request(f"speech_{i:04d}", "", [{"type": "text", "text": c}]) for i, c in enumerate(chunks)]
    return Plan(kind="speech", requests=requests, meta={})


def speech_note(spec: dict) -> str:
    """料金の内訳に出す、何の音声か（「原文の第3版の音声」「英語の第1版の音声」）。"""
    version = store.get_version(spec["doc_id"], spec["version_id"])
    if version is None:
        return "音声ファイル"
    try:
        label = translate.language_of(version["lang"]).label if version["lang"] else "原文"
    except KeyError:
        label = version["lang"]
    return f"{label}の第{version['number']}版の音声"


def finish_speech(job: dict, plan: Plan, found: list[dict | None], progress: Progress) -> int | None:
    """終わった区切りの音声をつないで、その版の音声ファイルにする。1 つも終わっていなければ（取り消したとき）、何も残さない。

    料金は、まだ記録していない区切りの分を、文書の料金（extra_costs の speech）に足す。
    途中までのものは data/jobs/<番号>/ を残し、あとで同じ仕事を続けて残りを作れるようにする。
    """
    job_id, spec = job["id"], job["options"]["speech"]
    if not any(found):
        store.delete_job(job_id)
        return None
    job_dir = store.job_dir(job_id)
    charged = set(job["options"].get("charged", []))
    new = [i for i, r in enumerate(found) if r and i not in charged]
    missing = [i for i, r in enumerate(found) if r is None]
    if new:
        progress.start(speech.STAGE_SAVE)
        store.update_job(job_id, status="saving")
        rate = next(r["rate"] for r in found if r)
        gap = speech.silence(rate)
        out = job_dir / "audio.mp3"
        seconds = 0.0
        with out.open("wb") as f:
            for n, i in enumerate(i for i, r in enumerate(found) if r):
                if n:
                    f.write(gap)
                    seconds += speech.GAP_SECONDS
                f.write(result_path(job_dir, i).with_suffix(".mp3").read_bytes())
                seconds += found[i]["seconds"]
        info = {"seconds": round(seconds, 1), "parts": len(found), "missing": len(missing), "model": job["model"]}
        store.save_audio(spec["doc_id"], spec["version_id"], out, info)
        usage = job_usage(job)
        for i in new:
            usage.absorb(found[i]["usage"])
        store.add_extra_cost(spec["doc_id"], "speech", speech_note(spec), usage.to_dict())
    done = len(found) - len(missing)
    if missing:
        options = {**job["options"], "charged": sorted(charged | set(new)), "missing": missing}
        store.update_job(job_id, status="done", done=done, options=json.dumps(options))
    else:
        store.update_job(job_id, status="done", done=done)
        shutil.rmtree(job_dir, ignore_errors=True)
    return spec["doc_id"]


def resume_now_job(job_id: str, extra_usd: float | None) -> bool:
    """一時停止・失敗・途中まで保存した仕事を、続きから進められるようにする（呼ぶ側がスレッドで run_now_job を動かす）。

    extra_usd は、これから使ってよいと承知した額（None なら上限なし）。承知した額は、ここまでに使った額に足したものになる。
    続けられない仕事なら False。
    """
    job = store.get_job(job_id)
    if job is None or job["mode"] != "now" or not store.job_dir(job_id).exists():
        return False
    partial = job["status"] == "done" and job["options"].get("missing")
    if job["status"] not in ("paused", "error") and not partial:
        return False
    spent_usd = (spent(job) or {}).get("usd", 0.0)
    options = {**job["options"], "limit_usd": None if extra_usd is None else spent_usd + extra_usd}
    store.update_job(job_id, status="running", error=None, options=json.dumps(options))
    return True


def finish_here(job_id: str) -> int | None:
    """一時停止・失敗した仕事を、終わったページまでで保存する。保存した文書の番号（何も残さなかったら None）。"""
    job = store.get_job(job_id)
    if job is None or job["status"] not in ("paused", "error"):
        return None
    plan = load_plan(store.job_dir(job_id))
    return finish_now_job(job_id, plan, Progress())


def remaining_estimate(job: dict) -> float | None:
    """まだのページを変換する見込みの高い方（米ドル）。終わったページの平均から出す。分からなければ None。"""
    job_dir = store.job_dir(job["id"])
    if not job["total"] or not (job_dir / "results").exists():
        return None
    done = [r for r in results(job_dir, job["total"]) if r]
    if not done:
        return None
    left = job["total"] - len(done)
    return sum(r["usage"]["usd"] for r in done) / len(done) * left * ESTIMATE_HIGH_FACTOR


def cancel_now_job(job_id: str) -> None:
    """取り消す。頼んでいる途中のページ（最大 PARALLEL_REQUESTS）は終わるのを待ち、そこまでで保存する。"""
    job = store.get_job(job_id)
    if job is None:
        return
    if job["status"] in ("preparing", "running"):
        store.update_job(job_id, status="canceling")
    elif job["status"] == "paused":
        finish_here(job_id)  # 止まっているものは、終わったページまでで保存する
    elif job["status"] == "error":
        store.delete_job(job_id)
