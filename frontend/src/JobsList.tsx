// 進行中の変換の一覧（ほかのタブやページを閉じる前に始めた通常の変換と、ゆっくり変換）。
// 終わったものは「結果を表示」で開ける（「変換履歴」にも入る）。
// 取り消しは確かめてから行う。通常の変換は終わったページを保存し、ゆっくり変換は終わっていた分の料金がかかる。

import { useEffect, useRef, useState } from "react";
import type { Job, Progress } from "./api";
import { costLabel, formatDate, formatJpy } from "./format";
import { CheckIcon, WarningIcon } from "./icons";
import ProgressView from "./ProgressView";

/** 終わったが、まだ開いていないもの（別の結果を見ていたときなど） */
export type FinishedJob = { id: string; source_name: string; document_id: number; notified?: boolean };

type Props = {
  jobs: Job[];
  finished: FinishedJob[];
  onCancel: (job: Job) => Promise<void>;
  /** 止まった（承知した額を超えそうになった）・失敗した通常の変換を続ける */
  onResume: (job: Job) => Promise<void>;
  /** 止まった・失敗した通常の変換を、終わったページまでで保存する */
  onFinish: (job: Job) => Promise<void>;
  onOpen: (item: FinishedJob) => void;
  onDismiss: (item: FinishedJob) => void;
  /** モデルの id から画面に出す名前（分からなければ「AI」） */
  modelLabel: (id: string | null) => string;
};

/** 読み上げ用の状態の文（取り消しボタンの説明にも使う） */
function statusText(job: Job, label: string) {
  switch (job.status) {
    case "preparing": {
      const p = job.progress;
      const stage = p && p.current >= 0 ? p.stages[p.current] : null;
      const count = p?.total ? `（${p.done ?? 0} / ${p.total} ${p.unit}）` : "";
      return stage ? `準備中：${stage}${count}` : "準備中";
    }
    case "running": {
      const p = job.progress;
      const count = job.total ? `（${job.done} / ${job.total} ${p?.unit || "ページ"}）` : "";
      const spent = job.spent ? `・ここまで ${costLabel(job.spent)}` : "";
      return `${job.kind === "speech" ? "音声ファイルの作成中" : "変換中"}${count}${spent}`;
    }
    case "paused": {
      const unit = job.translate_lang || job.kind === "speech" ? "区切り" : job.progress?.unit || "ページ";
      const spent = job.spent ? `・ここまで 約 ${formatJpy(job.spent.jpy)} 円` : "";
      const rest = job.remaining_jpy !== null ? `・残り 約 ${formatJpy(job.remaining_jpy)} 円` : "";
      return `停止中（${job.done} / ${job.total} ${unit}）${spent}${rest}`;
    }
    case "canceling":
      return "取り消し中。頼んでいる途中のページが終わったら、そこまでを保存します";
    case "waiting":
      return job.total
        ? `${label} に送りました。順番を待っているか、処理しています（${job.done} / ${job.total} 終わりました）`
        : `${label} に送りました`;
    case "saving":
      return "結果の保存中";
    case "error":
      return job.error ?? "失敗";
    default:
      return "";
  }
}

/** 待っているものの進み具合を、進み具合の部品（ProgressView）の形にする */
function jobProgress(job: Job, label: string): Progress | null {
  if (job.status === "preparing" || job.status === "running") return job.progress;
  if (job.status === "waiting")
    return { stages: ["準備", `${label} による処理`, "保存"], current: 1, done: job.done, total: job.total || null, unit: "件" };
  if (job.status === "saving") return { stages: ["準備", `${label} による処理`, "保存"], current: 2, done: null, total: null, unit: "" };
  return null;
}

export default function JobsList({ jobs, finished, onCancel, onResume, onFinish, onOpen, onDismiss, modelLabel }: Props) {
  const [confirmingId, setConfirmingId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const act = async (job: Job, f: (job: Job) => Promise<void>) => {
    setBusyId(job.id);
    try {
      await f(job);
    } finally {
      setBusyId(null);
    }
  };
  const confirmRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (confirmingId) confirmRef.current?.focus();
  }, [confirmingId]);

  if (jobs.length === 0 && finished.length === 0) return null;
  return (
    <section aria-labelledby="jobs-heading" className="card jobs-card">
      <h2 id="jobs-heading" tabIndex={-1}>
        進行中の変換
      </h2>
      <p className="muted small">ページを閉じても、サーバーで続きます。</p>
      <details className="disclosure">
        <summary>くわしく</summary>
        <p>
          終わったとき、画面で何もしていなければ結果を開きます。別の結果を見ているときなどは、ページ上部とこの欄に「結果を表示」が出ます。結果は「変換履歴」にも入ります。
        </p>
        <p>ゆっくり変換は料金が半分で、数分〜最長 24 時間かかります。</p>
      </details>
      <ul className="jobs-list">
        {finished.map((item) => (
          <li key={item.id} className="job-item done">
            <div className="job-main">
              <span className="job-icon" aria-hidden="true">
                <CheckIcon />
              </span>
              <div className="job-body">
                <p className="job-name">{item.source_name}</p>
                <p className="job-status">終わりました</p>
              </div>
              <div className="job-confirm">
                <button type="button" className="button primary small" onClick={() => onOpen(item)}>
                  結果を表示<span className="visually-hidden">（{item.source_name}）</span>
                </button>
                <button
                  type="button"
                  className="button secondary small"
                  aria-label={`${item.source_name} の「終わりました」の表示を消す（結果は「変換履歴」に残ります）`}
                  onClick={() => onDismiss(item)}
                >
                  非表示
                </button>
              </div>
            </div>
          </li>
        ))}
        {jobs.map((job) => {
          const active = job.status !== "error" && job.status !== "paused";
          // 止まった・失敗した通常の変換は、続けるか、終わったページまでで保存するかを選べる
          const stopped = job.mode === "now" && (job.status === "paused" || (job.status === "error" && job.done > 0));
          const statusId = `job-status-${job.id}`;
          return (
            <li key={job.id} className={`job-item ${job.status}`}>
              <div className="job-main">
                {!active && (
                  <span className="job-icon" aria-hidden="true">
                    <WarningIcon />
                  </span>
                )}
                <div className="job-body">
                  <p className="job-name">{job.source_name}</p>
                  {active ? (
                    <>
                      {/* 見た目は進み具合の部品。読み上げでは状態の文を読む */}
                      <div aria-hidden="true">
                        <ProgressView
                          compact
                          progress={jobProgress(job, modelLabel(job.model))}
                          waitingText={
                            job.status === "preparing"
                              ? "準備中"
                              : job.mode === "now"
                                ? "変換中"
                                : `${modelLabel(job.model)} に送信済み`
                          }
                        />
                      </div>
                      <p id={statusId} className="visually-hidden">
                        {statusText(job, modelLabel(job.model))}
                      </p>
                      <p className="job-status muted">
                        {job.mode === "now" ? `${statusText(job, "")}・` : ""}
                        {formatDate(job.created_at)}に{job.mode === "now" ? "開始" : "送信"}
                      </p>
                    </>
                  ) : (
                    <p id={statusId} className="job-status">
                      {statusText(job, modelLabel(job.model))}
                      <span className="muted">
                        ・{formatDate(job.created_at)}に{job.mode === "now" ? "開始" : "送信"}
                      </span>
                    </p>
                  )}
                </div>
                {stopped ? (
                  <div className="job-confirm" role="group" aria-label={`${job.source_name} の変換をどうするか`}>
                    <button
                      type="button"
                      className="button primary small"
                      aria-describedby={statusId}
                      disabled={busyId === job.id}
                      onClick={() => act(job, onResume)}
                    >
                      続ける
                    </button>
                    <button
                      type="button"
                      className="button secondary small"
                      aria-describedby={statusId}
                      disabled={busyId === job.id}
                      onClick={() => act(job, onFinish)}
                    >
                      ここまでで終える
                    </button>
                  </div>
                ) : job.status === "canceling" || job.status === "saving" ? null : confirmingId === job.id ? (
                  <div className="job-confirm" role="group" aria-label={`${job.source_name} の取り消しの確認`}>
                    <button
                      type="button"
                      ref={confirmRef}
                      className="button danger small"
                      onClick={async () => {
                        await onCancel(job);
                        setConfirmingId(null);
                      }}
                    >
                      {job.mode === "now"
                        ? "取り消し確定（終わったページは保存します）"
                        : "取り消し確定（終わっていた分の料金はかかります）"}
                    </button>
                    <button type="button" className="button secondary small" onClick={() => setConfirmingId(null)}>
                      戻る
                    </button>
                  </div>
                ) : (
                  <button
                    type="button"
                    className="button secondary small"
                    aria-label={`${job.source_name} の${active ? "変換を取り消す" : "表示を消す"}`}
                    aria-describedby={statusId}
                    onClick={() => (active ? setConfirmingId(job.id) : onCancel(job))}
                  >
                    {active ? "取り消し" : "非表示"}
                  </button>
                )}
              </div>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
