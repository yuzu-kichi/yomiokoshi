// 横のパネルの「元のページ」タブ。本文で読んでいるページの画像を出して、見比べられるようにする。
// 画像そのものは見える人のためのものなので読み上げでは飛ばす（aria-hidden）。
// 前後のページへ移るボタンと、別ウィンドウで開くリンクは、キーボードでも使える。

import { pageImageUrl } from "./api";

type Props = {
  docId: number;
  createdAt: string;
  /** 画像のあるページの番号（昇順） */
  pages: number[];
  /** 本文で今読んでいるページ */
  current: number;
  unit: string;
  total: number | null;
  large: boolean;
  onToggleLarge: () => void;
  /** そのページへ移る（本文もそのページの区切りの行までスクロールし、フォーカスを移す） */
  onGo: (page: number) => void;
  onOpenWindow: (url: string) => void;
};

export default function PagePanel({
  docId,
  createdAt,
  pages,
  current,
  unit,
  total,
  large,
  onToggleLarge,
  onGo,
  onOpenWindow,
}: Props) {
  const has = pages.includes(current);
  const prev = [...pages].reverse().find((n) => n < current);
  const next = pages.find((n) => n > current);
  const url = has ? pageImageUrl(docId, current, createdAt) : null;
  const label = `${current}${unit}目`;

  return (
    <div className="page-panel">
      <p className="page-panel-title">
        {label}
        {total ? `（全${total}${unit}）` : ""}
      </p>

      {url ? (
        <button
          type="button"
          className="page-panel-image"
          tabIndex={-1}
          aria-hidden="true"
          title={large ? "クリックで標準サイズ" : "クリックで拡大"}
          onClick={onToggleLarge}
        >
          <img src={url} alt="" />
        </button>
      ) : (
        <p className="page-panel-empty">このページの画像はありません（非表示のスライドなど）。</p>
      )}

      {pages.length > 1 && (
        <div className="page-panel-nav">
          <button type="button" className="button secondary small" disabled={prev === undefined} onClick={() => prev !== undefined && onGo(prev)}>
            ← 前へ{prev !== undefined && `（${prev}${unit}目）`}
          </button>
          <button type="button" className="button secondary small" disabled={next === undefined} onClick={() => next !== undefined && onGo(next)}>
            次へ{next !== undefined && `（${next}${unit}目）`} →
          </button>
        </div>
      )}

      {url && (
        <a
          href={url}
          target="yomiokoshi-page-image"
          className="text-link page-window-link"
          onClick={(e) => {
            e.preventDefault();
            onOpenWindow(url);
          }}
        >
          {label}の画像を別ウィンドウで開く
        </a>
      )}
    </div>
  );
}
