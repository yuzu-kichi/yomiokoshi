// 進み具合の表示。見積もり中・変換中・ゆっくり変換の一覧の 3 か所で同じ部品を使う。
// 読み上げはこの部品ではしない（毎秒変わる数字を読まないため）。工程が変わったときの知らせは呼ぶ側が出す。

import type { Progress } from "./api";
import { formatElapsed } from "./format";
import { SpinnerIcon } from "./icons";

type Props = {
  /** 「費用を見積もっています」「変換しています」など。compact のときは出さない */
  title?: string;
  progress: Progress | null;
  /** 経過秒数。ゆっくり変換では出さない */
  elapsed?: number;
  /** 「目安 1〜2分（2ページ）」 */
  estimate?: string;
  /** 下の補足 */
  note?: string;
  /** 工程の一覧を出さず、今の工程だけを 1 行で出す（ゆっくり変換の一覧） */
  compact?: boolean;
  /** 工程がまだ分からないときの文 */
  waitingText?: string;
};

function ratioOf(p: Progress | null) {
  return p && p.total ? Math.min(1, (p.done ?? 0) / p.total) : null;
}

/** 割合の棒。割合が分からないときは、動いていることだけを示す縞の棒 */
function Bar({ ratio }: { ratio: number | null }) {
  return ratio === null ? (
    <span className="pv-bar indeterminate" aria-hidden="true">
      <span />
    </span>
  ) : (
    <span className="pv-bar" aria-hidden="true">
      <span style={{ width: `${Math.round(ratio * 100)}%` }} />
    </span>
  );
}

export default function ProgressView({ title, progress, elapsed, estimate, note, compact, waitingText }: Props) {
  const current = progress && progress.current >= 0 ? progress.current : -1;
  const stage = current >= 0 ? progress!.stages[current] : null;
  const count = progress?.total ? `${progress.done ?? 0} / ${progress.total} ${progress.unit}` : null;
  const ratio = ratioOf(progress);

  if (compact) {
    return (
      <div className="pv compact">
        <p className="pv-line">
          <span className="pv-mark current" aria-hidden="true">
            <SpinnerIcon />
          </span>
          <span className="pv-stage">
            {stage ?? waitingText ?? "準備中"}
            {stage && progress && <span className="pv-step">（{current + 1} / {progress.stages.length} 工程）</span>}
          </span>
          {count && <span className="pv-count">{count}</span>}
        </p>
        <Bar ratio={ratio} />
      </div>
    );
  }

  return (
    <div className="pv">
      {(title || elapsed !== undefined) && (
        <div className="pv-head">
          {title && <p className="pv-title">{title}</p>}
          {elapsed !== undefined && (
            <p className="pv-time">
              <span className="muted">経過</span> <strong>{formatElapsed(elapsed)}</strong>
              {estimate && <span className="muted">／{estimate}</span>}
            </p>
          )}
        </div>
      )}
      {progress && progress.stages.length > 0 ? (
        <ol className="pv-stages" aria-label="工程">
          {progress.stages.map((name, i) => {
            const state = i < current ? "done" : i === current ? "current" : "todo";
            return (
              <li key={name} className={`pv-stage-item ${state}`} aria-current={state === "current" ? "step" : undefined}>
                <span className={`pv-mark ${state}`} aria-hidden="true">
                  {state === "done" ? "✓" : state === "current" ? <SpinnerIcon /> : i + 1}
                </span>
                <span className="pv-stage">
                  {name}
                  {state === "done" && <span className="visually-hidden">（完了）</span>}
                  {state === "current" && <span className="visually-hidden">（作業中）</span>}
                </span>
                {state === "current" && count && <span className="pv-count">{count}</span>}
                {state === "current" && (
                  <span className="pv-stage-bar">
                    <Bar ratio={ratio} />
                  </span>
                )}
              </li>
            );
          })}
        </ol>
      ) : (
        <>
          <p className="pv-line">
            <span className="pv-mark current" aria-hidden="true">
              <SpinnerIcon />
            </span>
            <span className="pv-stage">{waitingText ?? "ファイルを送っています…"}</span>
          </p>
          <Bar ratio={null} />
        </>
      )}
      {note && <p className="pv-note">{note}</p>}
    </div>
  );
}
