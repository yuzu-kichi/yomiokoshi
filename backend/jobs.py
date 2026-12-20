"""ゆっくり変換（LLM の Batch API）。料金は半分だが、終わるまで数分〜最長 24 時間かかる。

流れ:
1. start_job: 準備（PDF にする・ページを画像にする・OCR）をして、Claude への頼みごとをまとめて送る。
   組み立てに要るもの（Plan の meta・元のページの画像・頼みごと）は data/jobs/<番号>/ に残す。
2. poll_jobs: サーバーが定期的に Batch の状態を確かめ、終わっていたら finish_job で文書として保存する。
   ページを閉じても、サーバーを再起動しても、送ったものは続きから受け取れる。

すぐ返事を待つ変換と同じ Plan / assemble を使うので、出来上がる本文は同じ形になる。
"""

import json
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

import store
import llm
from llm import CreditError, MissingKeyError, Usage
from pipeline import (
    STAGE_CLAUDE,
    Plan,
    Prepared,
    Progress,
    Section,
    make_plan,
    assemble,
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
        text=to_text(sections),
        page_images={s.number: s.image for s in sections if s.number is not None and s.image},
        conversion_seconds=round(time.time() - started, 1),
    )
    # 後で見比べたり変換し直したりできるよう、元のファイルも残す
    store.save_original(doc_id, data)
    return doc_id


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
        plan = make_plan(prep, progress)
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


def recover_jobs() -> None:
    """サーバーの起動時に呼ぶ。準備の途中で止まった仕事は、続けられないので error にする。"""
    for job in store.list_jobs(("preparing", "saving")):
        if job["status"] == "preparing":
            store.update_job(job["id"], status="error", error="準備の途中でサーバーが止まりました。もう一度変換してください。")
        else:
            # 保存の途中で止まったものは、もう一度確かめ直して保存する
            store.update_job(job["id"], status="waiting")

