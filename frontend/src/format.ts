// 表示用の整形。

export function suffixOf(name: string) {
  const i = name.lastIndexOf(".");
  return i < 0 ? "" : name.slice(i).toLowerCase();
}

export function pageUnit(name: string) {
  return suffixOf(name) === ".pptx" ? "枚" : "ページ";
}

export function formatSize(bytes: number) {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export function formatJpy(jpy: number) {
  return jpy < 1 ? jpy.toFixed(2) : jpy.toFixed(1);
}

/** 「約 8.0 円（0.0533 ドル）」 */
export function formatCost(usd: number, jpy: number) {
  return `約 ${formatJpy(jpy)} 円（${usd.toFixed(4)} ドル）`;
}

type OneCost = { usd: number; jpy: number };
type CostTotals = { total_jpy: number };

/** 1 回の料金 */
export function costLabel(cost: OneCost) {
  return formatCost(cost.usd, cost.jpy);
}

/** 文書の料金の合計 */
export function totalCostLabel(d: CostTotals) {
  return `約 ${formatJpy(d.total_jpy)} 円`;
}

export function formatElapsed(seconds: number) {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

/** サーバーの日時（ISO 形式）を、この端末の時刻で「12月5日 21:17」のように出す */
export function formatDate(iso: string) {
  return new Date(iso).toLocaleString("ja-JP", {
    month: "long",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** 「45秒」「2分13秒」「1時間5分」 */
export function formatDuration(seconds: number) {
  const s = Math.round(seconds);
  if (s < 60) return `${s}秒`;
  if (s < 3600) return `${Math.floor(s / 60)}分${s % 60 ? `${s % 60}秒` : ""}`;
  const m = Math.round((s % 3600) / 60);
  return `${Math.floor(s / 3600)}時間${m ? `${m}分` : ""}`;
}

export function truncate(text: string, max: number) {
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

/** 真ん中を「…」で省く（拡張子が見えるように）。例「01 ハンドブック…向け.txt」 */
export function truncateMiddle(text: string, max: number) {
  if (text.length <= max) return text;
  const tail = Math.ceil((max - 1) / 2);
  return `${text.slice(0, max - 1 - tail)}…${text.slice(text.length - tail)}`;
}

// ---- 読み方の形式 ----
//
// 保存している本文（変換結果・チャットで直した版）は、図の説明を［図：…］、区切りの行を
// 「3ページ目（全16ページ）」の形で持っている。表示とダウンロードのときだけ、選んだ形式に置き換える。
// Claude は呼ばないので料金はかからず、チャットで直すときも保存している形のまま渡す。

export type ReadingStyle = "words" | "symbols";

export const READING_STYLES: { value: ReadingStyle; label: string; description: string }[] = [
  {
    value: "words",
    label: "ことばで示す（おすすめ）",
    description:
      "「図の説明：〜。図の説明ここまで。」「1ページ目、全16ページ中。」「2ページ目。」のように、記号を使わずに示します。記号を読まない設定のスクリーンリーダーでも、どこからどこまでが図の説明か分かります。",
  },
  {
    value: "symbols",
    label: "記号で囲む",
    description:
      "「［図：〜］」「1ページ目（全16ページ）」「2ページ目」のように、かっこで示します。点字ディスプレイで読む人や、記号もすべて読み上げる設定の人に向いています。",
  },
];

// ［図：…］［写真：…］など。「：」の前は短い種類名だけを対象にする
const BRACKETED_DESCRIPTION = /［([^：］\n]{1,8})：([\s\S]*?)］/g;
// 区切りの行：「3ページ目（全16ページ）」「5枚目（全12枚）」
const POSITION_LINE = /^(\d+)(ページ|枚)目（全(\d+)(ページ|枚)）$/gm;
// 空行（空白だけの行も含む）。1 つ以上続く空行を取り除く
const BLANK_LINES = /\n(?:[ \t\u3000]*\n)+/g;
// 区切りの行の目印（本文には出てこない制御文字）
const PAGE_BREAK_MARK = "\u0000";

/**
 * 表示・ダウンロード用に整える。どちらの形式でも共通して:
 * - 空行を取り除く。空行があると読み上げが止まったり「空行」と読まれたりするため。
 *   ただしページ（枚）の境目、つまり区切りの行の前にだけは空行を 1 つ入れる。
 * - 全体のページ数（枚数）は最初の区切りの行にだけ付ける。毎回聞くと冗長なため。
 */
export function applyReadingStyle(text: string, style: ReadingStyle) {
  let out = text;
  if (style === "words") {
    out = out.replace(BRACKETED_DESCRIPTION, (_, kind: string, body: string) => {
      const sentence = body.trim().replace(/[。．]$/, "");
      // 一文だけなら終わりの印は付けない（短い説明が冗長にならないように）
      const multiple = sentence.includes("。");
      return `${kind}の説明：${sentence}。${multiple ? `${kind}の説明ここまで。` : ""}`;
    });
  }
  let first = true;
  out = out.replace(POSITION_LINE, (_, n: string, unit: string, total: string, totalUnit: string) => {
    const withTotal = first;
    first = false;
    const line =
      style === "words"
        ? withTotal
          ? `${n}${unit}目、全${total}${totalUnit}中。`
          : `${n}${unit}目。`
        : withTotal
          ? `${n}${unit}目（全${total}${totalUnit}）`
          : `${n}${unit}目`;
    // 空行を取り除いたあとで境目に空行を戻せるよう、区切りの行に目印を付けておく
    return PAGE_BREAK_MARK + line;
  });
  return out
    .replace(BLANK_LINES, "\n")
    .trim()
    .replaceAll(`\n${PAGE_BREAK_MARK}`, "\n\n")
    .replaceAll(PAGE_BREAK_MARK, "");
}

// 表示用のテキスト（applyReadingStyle を通したもの）の区切りの行。どちらの形式にも合う
const SHOWN_POSITION_LINE = /^(\d+)(?:ページ|枚)目(?:、全\d+(?:ページ|枚)中。|（全\d+(?:ページ|枚)）|。)?$/;

export type PageBlock = { number: number | null; text: string };

/** 表示用のテキストを、区切りの行ごとのまとまりに分ける（元のページの画像と並べるため） */
export function splitPages(shown: string): PageBlock[] {
  const blocks: PageBlock[] = [];
  let current: PageBlock = { number: null, text: "" };
  for (const line of shown.split("\n")) {
    const m = SHOWN_POSITION_LINE.exec(line);
    if (m) {
      if (current.text.trim()) blocks.push(current);
      current = { number: Number(m[1]), text: line };
    } else {
      current.text += current.text ? `\n${line}` : line;
    }
  }
  if (current.text.trim()) blocks.push(current);
  return blocks.map((b) => ({ ...b, text: b.text.trim() }));
}

export type TextSegment = { text: string; page: number | null };

/**
 * 表示用のテキストを、区切りの行（「3ページ目、全16ページ中。」など）とそれ以外に分ける。
 * 本文は 1 つの pre-wrap のまま表示し、区切りの行にだけ目印（id・data-page）を付けるため。
 * 区切りの行の前後の改行は、行を囲む要素がブロックなので落とす（空行が二重にならないように）。
 */
export function textSegments(shown: string): TextSegment[] {
  const segments: TextSegment[] = [];
  let buffer: string[] = [];
  const flush = () => {
    const text = buffer.join("\n").replace(/^\n+|\n+$/g, "");
    if (text) segments.push({ text, page: null });
    buffer = [];
  };
  for (const line of shown.split("\n")) {
    const m = SHOWN_POSITION_LINE.exec(line);
    if (m) {
      flush();
      segments.push({ text: line, page: Number(m[1]) });
    } else {
      buffer.push(line);
    }
  }
  flush();
  return segments;
}

// ---- ページを手で直す ----

/** 本文の中の 1 ページ分のまとまり。page は区切りの行の番号（区切りより前の部分は 0） */
export type PageBlockView = { page: number; marker: string | null; text: string };

/** 表示用の区切り（textSegments の結果）を、ページごとのまとまりにする。中身が空のページも残す */
export function pageBlocks(segments: TextSegment[]): PageBlockView[] {
  const blocks: PageBlockView[] = [];
  for (const seg of segments) {
    if (seg.page !== null) {
      blocks.push({ page: seg.page, marker: seg.text, text: "" });
    } else if (blocks.length) {
      const last = blocks[blocks.length - 1];
      last.text = last.text ? `${last.text}\n${seg.text}` : seg.text;
    } else {
      blocks.push({ page: 0, marker: null, text: seg.text });
    }
  }
  return blocks;
}

// 保存している本文の区切りの行（サーバーの pages.py と同じ）
const RAW_POSITION_LINE = /^(\d+)(?:ページ|枚)目（全\d+(?:ページ|枚)）$/gm;

/** 保存している本文から、1 ページ分の中身（区切りの行を除く）を取り出す。手で直す欄に入れるもの */
export function rawPageBody(text: string, page: number): string {
  const markers = [...text.matchAll(RAW_POSITION_LINE)];
  if (!markers.length) return page === 0 ? text.trim() : "";
  if (page === 0) return text.slice(0, markers[0].index).trim();
  const i = markers.findIndex((m) => Number(m[1]) === page);
  if (i < 0) return "";
  const start = markers[i].index! + markers[i][0].length;
  const end = i + 1 < markers.length ? markers[i + 1].index : text.length;
  return text.slice(start, end).trim();
}
