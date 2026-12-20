// ゆっくり変換（Batch API、料金は半分）の一覧。終わったものは「結果を開く」で開ける（「これまでの変換」にも入る）。
// 取り消しは確かめてから行う（送ったあとに取り消しても、終わっていた分の料金はかかる）。

import { useEffect, useRef, useState } from "react";
import type { Job, Progress } from "./api";
import { formatDate } from "./format";
import { CheckIcon, WarningIcon } from "./icons";
import ProgressView from "./ProgressView";

/** 終わったが、まだ開いていないもの（別の結果を見ていたときなど） */
export type FinishedJob = { id: string; source_name: string; document_id: number; notified?: boolean };

type Props = {
  jobs: Job[];
  finished: FinishedJob[];
  onCancel: (job: Job) => Promise<void>;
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
  if (job.status === "preparing") return job.progress;
  if (job.status === "waiting")
    return { stages: ["準備", `${label} による処理`, "保存"], current: 1, done: job.done, total: job.total || null, unit: "件" };
  if (job.status === "saving") return { stages: ["準備", `${label} による処理`, "保存"], current: 2, done: null, total: null, unit: "" };
  return null;
}

export default function JobsList({ jobs, finished, onCancel, onOpen, onDismiss, modelLabel }: Props) {
  const [confirmingId, setConfirmingId] = useState<string | null>(null);
  const confirmRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (confirmingId) confirmRef.current?.focus();
  }, [confirmingId]);

  if (jobs.length === 0 && finished.length === 0) return null;
  return (
    <section aria-labelledby="jobs-heading" className="card jobs-card">
      <h2 id="jobs-heading" tabIndex={-1}>
        ゆっくり変換
      </h2>
      <p className="muted small">料金が半分。数分〜最長 24 時間かかり、ページを閉じても続きます。</p>
      <details className="disclosure">
        <summary>くわしく</summary>
        <p>
          終わったとき、画面で何もしていなければ結果を開きます。別の結果を見ているときなどは、ページ上部とこの欄に「結果を表示」が出ます。結果は「変換履歴」にも入ります。
        </p>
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
          const active = job.status !== "error";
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
                          waitingText={job.status === "preparing" ? "準備中" : `${modelLabel(job.model)} に送信済み`}
                        />
                      </div>
                      <p id={statusId} className="visually-hidden">
                        {statusText(job, modelLabel(job.model))}
                      </p>
                      <p className="job-status muted">{formatDate(job.created_at)}に送信</p>
                    </>
                  ) : (
                    <p id={statusId} className="job-status">
                      {statusText(job, modelLabel(job.model))}
                      <span className="muted">・{formatDate(job.created_at)}に送信</span>
                    </p>
                  )}
                </div>
                {confirmingId === job.id ? (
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
                      取り消し確定（終わっていた分の料金はかかります）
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
