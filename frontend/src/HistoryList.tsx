// これまでの変換の一覧。ファイル名のボタンで開く。削除は確認してから行う。

import { useEffect, useRef, useState } from "react";
import { thumbnailUrl, type DocumentSummary } from "./api";
import { billedCostLabel, formatDate, suffixOf } from "./format";
import { SpeakerIcon } from "./icons";

type Props = {
  documents: DocumentSummary[] | null; // null は読み込み中
  openId: number | null;
  busyId: number | null; // 開いている・削除している最中の文書
  onOpen: (id: number) => void;
  onDelete: (id: number) => Promise<boolean>;
};

export default function HistoryList({ documents, openId, busyId, onOpen, onDelete }: Props) {
  const [confirmingId, setConfirmingId] = useState<number | null>(null);
  const confirmButtonRef = useRef<HTMLButtonElement>(null);
  const deleteButtonRefs = useRef(new Map<number, HTMLButtonElement>());
  const returnFocusRef = useRef<number | null>(null);

  // 確認を出したら「削除する」ボタンに移動する（読み上げで確認の文が続けて聞こえる）。
  // やめたときは、描き直された「削除」ボタンに戻す。
  useEffect(() => {
    if (confirmingId !== null) {
      confirmButtonRef.current?.focus();
    } else if (returnFocusRef.current !== null) {
      deleteButtonRefs.current.get(returnFocusRef.current)?.focus();
      returnFocusRef.current = null;
    }
  }, [confirmingId]);

  function cancel(id: number) {
    returnFocusRef.current = id;
    setConfirmingId(null);
  }

  async function confirmDelete(id: number) {
    const ok = await onDelete(id);
    if (ok) setConfirmingId(null);
  }

  return (
    <section aria-labelledby="history-heading" className="card history-card">
      <h2 id="history-heading" tabIndex={-1}>
        変換履歴
      </h2>
      {documents === null ? (
        <p className="muted">読み込み中…</p>
      ) : documents.length === 0 ? (
        <p className="muted">まだありません。変換した結果は、ここに残ります。</p>
      ) : (
        <>
          <p className="muted small">開くと、変換結果を読み直したり、チャットで直したりできます。</p>
          <ul className="history-list">
            {documents.map((d) => {
              const isOpen = d.id === openId;
              const isConfirming = d.id === confirmingId;
              const metaId = `history-meta-${d.id}`;
              const confirmId = `history-confirm-${d.id}`;
              const tagsId = `history-tags-${d.id}`;
              const hasTags = d.has_audio || d.translation_names.length > 0;
              const meta = [
                formatDate(d.created_at),
                d.pages ? `${d.pages}${d.page_unit}` : null,
                d.version_count > 1 ? `第${d.current_version}版を使用（全${d.version_count}版）` : "第1版",
                billedCostLabel(d),
              ]
                .filter(Boolean)
                .join("・");
              return (
                <li key={d.id} className={`history-item${isOpen ? " open" : ""}${isConfirming ? " confirming" : ""}`}>
                  <div className="history-main">
                    <div className="history-thumb" aria-hidden="true">
                      {d.has_thumbnail ? (
                        <img src={thumbnailUrl(d.id, d.created_at)} alt="" loading="lazy" />
                      ) : (
                        <span>{suffixOf(d.source_name).slice(1).toUpperCase()}</span>
                      )}
                    </div>
                    <div className="history-body">
                      <button
                        type="button"
                        className="history-open"
                        aria-describedby={hasTags ? `${metaId} ${tagsId}` : metaId}
                        aria-current={isOpen ? "true" : undefined}
                        disabled={busyId !== null}
                        onClick={() => onOpen(d.id)}
                      >
                        {d.source_name}
                      </button>
                      <p id={metaId} className="history-meta">
                        {isOpen && <span className="open-badge" aria-hidden="true">表示中</span>}
                        {meta}
                        {isOpen && <span className="visually-hidden">・表示中</span>}
                      </p>
                      {hasTags && (
                        <p id={tagsId} className="history-tags">
                          {d.has_audio && (
                            <span className="history-tag">
                              <SpeakerIcon />
                              音声あり
                              {d.translation_names.length > 0 && <span className="visually-hidden">。</span>}
                            </span>
                          )}
                          {d.translation_names.length > 0 && (
                            <span className="history-tag">翻訳：{d.translation_names.join("・")}</span>
                          )}
                        </p>
                      )}
                    </div>
                    {!isConfirming && (
                      <button
                        type="button"
                        className="button secondary small history-delete"
                        ref={(el) => {
                          if (el) deleteButtonRefs.current.set(d.id, el);
                          else deleteButtonRefs.current.delete(d.id);
                        }}
                        aria-label={`${d.source_name} を削除`}
                        disabled={busyId !== null}
                        onClick={() => setConfirmingId(d.id)}
                      >
                        削除
                      </button>
                    )}
                  </div>

                  {isConfirming && (
                    <div className="delete-confirm" role="group" aria-labelledby={confirmId}>
                      <p id={confirmId} className="delete-confirm-text">
                        {d.source_name} を削除しますか？
                        {d.version_count > 1 ? `全${d.version_count}版と、` : ""}
                        チャットのやりとりも一緒に消え、元に戻せません。
                      </p>
                      <div className="delete-confirm-actions">
                        <button
                          type="button"
                          ref={confirmButtonRef}
                          className="button danger small"
                          aria-describedby={confirmId}
                          disabled={busyId !== null}
                          onClick={() => confirmDelete(d.id)}
                        >
                          {busyId === d.id ? "削除中…" : "削除"}
                        </button>
                        <button
                          type="button"
                          className="button secondary small"
                          disabled={busyId !== null}
                          onClick={() => cancel(d.id)}
                        >
                          キャンセル
                        </button>
                      </div>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </>
      )}
    </section>
  );
}
