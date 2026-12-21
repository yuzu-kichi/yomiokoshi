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

/** 変換履歴の料金（請求される額だけ） */
export function billedCostLabel(d: CostTotals) {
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

// ---- 言語 ----
//
// 翻訳の版は、区切りの行と図の説明が言語ごとの形になっている（サーバーの translate.py が作る形）。

import type { CustomLanguage } from "./api";

/** 版の言語。原文は空文字。決まった言語（ja・en・zh-Hans・ja-easy）のほか、名前で指定した言語の言語タグ（th など） */
export type Lang = string;

type Kind = "page" | "slide";

type LangForms = {
  /** 画面に出す名前 */
  label: string;
  /** 本文に付ける lang 属性 */
  htmlLang: string;
  /** ダウンロードのファイル名に付ける印 */
  fileTag: string;
  /** 保存している本文の区切りの行。n（番号）・kind（ページかスライドか）・total（全体の数）を取り出す
   * （名前で指定した言語は、スライドの行を sn・st で取り出す。markerOf で読む） */
  raw: RegExp;
  kindOf: (unit: string) => Kind;
  /** 表示する区切りの行。first は最初の区切り（全体の数を付ける） */
  words: (n: number, total: number, kind: Kind, first: boolean) => string;
  symbols: (n: number, total: number, kind: Kind, first: boolean) => string;
  /** 表示用のテキストの区切りの行（どちらの形式にも合う）。1 つめのグループが番号 */
  shown: RegExp;
  /** 図の説明（［図：…］など）。1 つめが種類、2 つめが中身 */
  figure: RegExp;
  /** 「ことばで示す」ときの図の説明。multiple は文が 2 つ以上あるか */
  figureWords: (kind: string, body: string, multiple: boolean) => string;
  /** 文の終わりの記号（図の説明の終わりを取るのと、文が複数あるかを見るのに使う） */
  stop: RegExp;
  /** 区切りの行の呼び方の例（「◯枚目」の行が区切りです） */
  markerExample: (kind: Kind) => string;
  /** 「ことばで示す」形がない（名前で指定した言語）。いつも「記号で囲む」形で出す */
  symbolsOnly?: boolean;
};

const JA_UNIT = { page: "ページ", slide: "枚" } as const;
const jaKind = (unit: string): Kind => (unit === "枚" ? "slide" : "page");
const JA_FIGURE = /［([^：］\n]{1,8})：([\s\S]*?)］/g;
const jaFigureWords = (kind: string, body: string, multiple: boolean) =>
  `${kind}の説明：${body}。${multiple ? `${kind}の説明ここまで。` : ""}`;

export const LANGS: Record<string, LangForms> = {
  "": {
    label: "原文",
    htmlLang: "ja",
    fileTag: "",
    raw: /^(?<n>\d+)(?<kind>ページ|枚)目（全(?<total>\d+)(?:ページ|枚)）$/gm,
    kindOf: jaKind,
    words: (n, t, k, first) => (first ? `${n}${JA_UNIT[k]}目、全${t}${JA_UNIT[k]}中。` : `${n}${JA_UNIT[k]}目。`),
    symbols: (n, t, k, first) => (first ? `${n}${JA_UNIT[k]}目（全${t}${JA_UNIT[k]}）` : `${n}${JA_UNIT[k]}目`),
    shown: /^(\d+)(?:ページ|枚)目(?:、全\d+(?:ページ|枚)中。|（全\d+(?:ページ|枚)）|。)?$/,
    figure: JA_FIGURE,
    figureWords: jaFigureWords,
    stop: /[。．]/,
    markerExample: (k) => `「◯${JA_UNIT[k]}目」`,
  },
  ja: {
    label: "日本語",
    htmlLang: "ja",
    fileTag: "_ja",
    raw: /^(?<n>\d+)(?<kind>ページ|枚)目（全(?<total>\d+)(?:ページ|枚)）$/gm,
    kindOf: jaKind,
    words: (n, t, k, first) => (first ? `${n}${JA_UNIT[k]}目、全${t}${JA_UNIT[k]}中。` : `${n}${JA_UNIT[k]}目。`),
    symbols: (n, t, k, first) => (first ? `${n}${JA_UNIT[k]}目（全${t}${JA_UNIT[k]}）` : `${n}${JA_UNIT[k]}目`),
    shown: /^(\d+)(?:ページ|枚)目(?:、全\d+(?:ページ|枚)中。|（全\d+(?:ページ|枚)）|。)?$/,
    figure: JA_FIGURE,
    figureWords: jaFigureWords,
    stop: /[。．]/,
    markerExample: (k) => `「◯${JA_UNIT[k]}目」`,
  },
  en: {
    label: "英語",
    htmlLang: "en",
    fileTag: "_en",
    raw: /^(?<kind>Page|Slide) (?<n>\d+) of (?<total>\d+)$/gm,
    kindOf: (unit) => (unit === "Slide" ? "slide" : "page"),
    words: (n, t, k, first) => `${k === "slide" ? "Slide" : "Page"} ${n}${first ? ` of ${t}` : ""}.`,
    symbols: (n, t, k, first) => `${k === "slide" ? "Slide" : "Page"} ${n}${first ? ` of ${t}` : ""}`,
    shown: /^(?:Page|Slide) (\d+)(?: of \d+)?\.?$/,
    figure: /\[([A-Za-z][A-Za-z ]{0,19}): ([\s\S]*?)\]/g,
    figureWords: (kind, body, multiple) =>
      `${kind} description: ${body}.${multiple ? ` End of ${kind.toLowerCase()} description.` : ""}`,
    stop: /\.(?=\s|$)/,
    markerExample: (k) => (k === "slide" ? "「Slide ◯」" : "「Page ◯」"),
  },
  "zh-Hans": {
    label: "中国語",
    htmlLang: "zh-Hans",
    fileTag: "_zh",
    raw: /^第(?<n>\d+)(?<kind>页|张幻灯片)（共(?<total>\d+)(?:页|张)）$/gm,
    kindOf: (unit) => (unit === "张幻灯片" ? "slide" : "page"),
    words: (n, t, k, first) =>
      k === "slide" ? `第${n}张幻灯片${first ? `，共${t}张` : ""}。` : `第${n}页${first ? `，共${t}页` : ""}。`,
    symbols: (n, t, k, first) =>
      k === "slide" ? `第${n}张幻灯片${first ? `（共${t}张）` : ""}` : `第${n}页${first ? `（共${t}页）` : ""}`,
    shown: /^第(\d+)(?:页|张幻灯片)(?:，共\d+(?:页|张)。|（共\d+(?:页|张)）|。)?$/,
    figure: JA_FIGURE,
    figureWords: (kind, body, multiple) => `${kind}的说明：${body}。${multiple ? `${kind}的说明结束。` : ""}`,
    stop: /[。]/,
    markerExample: (k) => (k === "slide" ? "「第◯张幻灯片」" : "「第◯页」"),
  },
  "ja-easy": {
    label: "やさしい日本語",
    htmlLang: "ja",
    fileTag: "_やさしい日本語",
    raw: /^(?<n>\d+)(?<kind>ページ|枚)目（全部で(?<total>\d+)(?:ページ|枚)）$/gm,
    kindOf: jaKind,
    words: (n, t, k, first) => (first ? `${n}${JA_UNIT[k]}目、全部で${t}${JA_UNIT[k]}。` : `${n}${JA_UNIT[k]}目。`),
    symbols: (n, t, k, first) => (first ? `${n}${JA_UNIT[k]}目（全部で${t}${JA_UNIT[k]}）` : `${n}${JA_UNIT[k]}目`),
    shown: /^(\d+)(?:ページ|枚)目(?:、全部で\d+(?:ページ|枚)。|（全部で\d+(?:ページ|枚)）|。)?$/,
    figure: JA_FIGURE,
    figureWords: jaFigureWords,
    stop: /[。．]/,
    markerExample: (k) => `「◯${JA_UNIT[k]}目」`,
  },
};

export const LANG_ORDER: Lang[] = ["", "ja", "en", "zh-Hans", "ja-easy"];

const escapeRegExp = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** 「หน้า {n} จาก {total}」のような形を正規表現の一部にする。n・total は、その名前のグループで取り出す（空なら取り出さない） */
function templatePattern(template: string, n: string, total: string) {
  return template
    .split(/(\{n\}|\{total\})/)
    .map((piece) => {
      if (piece === "{n}") return n ? `(?<${n}>\\d+)` : "(\\d+)";
      if (piece === "{total}") return total ? `(?<${total}>\\d+)` : "\\d+";
      return escapeRegExp(piece);
    })
    .join("");
}

const fill = (template: string, n: number, total: number) =>
  template.replace("{n}", String(n)).replace("{total}", String(total));

/** 名前で指定した言語（タイ語など）の形を LANGS に足す（もうあれば何もしない）。
 * 区切りの行はいつも全体の数を付けた形のまま、図の説明は［］ではなく [ภาพ: 〜] の形 */
export function registerLanguage(c: CustomLanguage) {
  if (LANGS[c.code]) return;
  const symbols = (n: number, t: number, k: Kind) => fill(k === "slide" ? c.slide : c.page, n, t);
  LANGS[c.code] = {
    label: c.label,
    htmlLang: c.code,
    fileTag: `_${c.code}`,
    raw: new RegExp(`^(?:${templatePattern(c.page, "n", "total")}|${templatePattern(c.slide, "sn", "st")})$`, "gm"),
    kindOf: () => "page",
    words: symbols,
    symbols,
    shown: new RegExp(`^(?:${templatePattern(c.page, "", "")}|${templatePattern(c.slide, "", "")})$`),
    figure: /\[([^:\]\n]{1,20}): ([\s\S]*?)\]/g,
    figureWords: (kind, body) => `[${kind}: ${body}]`,
    stop: /[.。!?！？]/,
    markerExample: (k) => `「${(k === "slide" ? c.slide : c.page).replace("{n}", "◯").replace("{total}", "◯")}」`,
    symbolsOnly: true,
  };
}

/** 区切りの行の一致（raw の groups）から、番号・全体の数・ページかスライドかを取り出す */
function markerOf(forms: LangForms, g: Record<string, string | undefined>): { n: number; total: number; kind: Kind } {
  if (g.sn !== undefined) return { n: Number(g.sn), total: Number(g.st), kind: "slide" };
  return { n: Number(g.n), total: Number(g.total), kind: forms.kindOf(g.kind ?? "") };
}

/** 表示用の区切りの行（shown）の一致から番号を取り出す（名前で指定した言語は、ページとスライドでグループが違う） */
const shownNumber = (m: RegExpExecArray) => Number(m[1] ?? m[2]);

/** 本文の区切りの行の形から、どの言語の形で書かれているかを見分ける（原文は、原文の言語によって形が違う） */
export function formsOf(text: string): Lang {
  for (const lang of ["en", "zh-Hans", "ja-easy"] as const) {
    if (new RegExp(LANGS[lang].raw.source, "m").test(text)) return lang;
  }
  return "";
}

/** 原文の言語（サーバーの language.LANGUAGES）。画面に出す名前と、本文に付ける lang 属性 */
export const SOURCE_LANGS: { code: string; label: string; htmlLang: string | undefined }[] = [
  { code: "ja", label: "日本語", htmlLang: "ja" },
  { code: "en", label: "英語", htmlLang: "en" },
  { code: "zh-Hans", label: "中国語（簡体字）", htmlLang: "zh-Hans" },
  { code: "zh-Hant", label: "中国語（繁体字）", htmlLang: "zh-Hant" },
  { code: "ko", label: "韓国語", htmlLang: "ko" },
  { code: "other", label: "その他", htmlLang: undefined },
];

export const sourceLangInfo = (code: string) => SOURCE_LANGS.find((l) => l.code === code) ?? SOURCE_LANGS[0];

export const isLang = (v: string): v is Lang => v in LANGS;

/** 文書の中の区切りの単位（ページかスライドか）。区切りの行の例を出すのに使う */
export function kindOfUnit(unit: string): Kind {
  return unit === "枚" ? "slide" : "page";
}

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
export function applyReadingStyle(text: string, style: ReadingStyle, lang: Lang = "") {
  const forms = LANGS[lang] ?? LANGS[""];
  let out = text;
  if (style === "words" && !forms.symbolsOnly) {
    const trailingStop = new RegExp(`(?:${forms.stop.source})$`);
    out = out.replace(forms.figure, (_, kind: string, body: string) => {
      const sentence = body.trim().replace(trailingStop, "");
      // 一文だけなら終わりの印は付けない（短い説明が冗長にならないように）
      return forms.figureWords(kind, sentence, forms.stop.test(sentence));
    });
  }
  let first = true;
  out = out.replace(new RegExp(forms.raw.source, "gm"), (...args) => {
    const m = markerOf(forms, args[args.length - 1]);
    const withTotal = first;
    first = false;
    const form = style === "words" ? forms.words : forms.symbols;
    const line = form(m.n, m.total, m.kind, withTotal);
    // 空行を取り除いたあとで境目に空行を戻せるよう、区切りの行に目印を付けておく
    return PAGE_BREAK_MARK + line;
  });
  return out
    .replace(BLANK_LINES, "\n")
    .trim()
    .replaceAll(`\n${PAGE_BREAK_MARK}`, "\n\n")
    .replaceAll(PAGE_BREAK_MARK, "");
}

// 表示用のテキスト（applyReadingStyle を通したもの）の区切りの行は LANGS の shown。どちらの形式にも合う

export type PageBlock = { number: number | null; text: string };

/** 表示用のテキストを、区切りの行ごとのまとまりに分ける（元のページの画像と並べるため） */
export function splitPages(shown: string, lang: Lang = ""): PageBlock[] {
  const blocks: PageBlock[] = [];
  let current: PageBlock = { number: null, text: "" };
  for (const line of shown.split("\n")) {
    const m = (LANGS[lang] ?? LANGS[""]).shown.exec(line);
    if (m) {
      if (current.text.trim()) blocks.push(current);
      current = { number: shownNumber(m), text: line };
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
export function textSegments(shown: string, lang: Lang = ""): TextSegment[] {
  const segments: TextSegment[] = [];
  let buffer: string[] = [];
  const flush = () => {
    const text = buffer.join("\n").replace(/^\n+|\n+$/g, "");
    if (text) segments.push({ text, page: null });
    buffer = [];
  };
  for (const line of shown.split("\n")) {
    const m = (LANGS[lang] ?? LANGS[""]).shown.exec(line);
    if (m) {
      flush();
      segments.push({ text: line, page: shownNumber(m) });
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

/** 保存している本文から、1 ページ分の中身（区切りの行を除く）を取り出す。手で直す欄に入れるもの。
 * 区切りの行の形は LANGS の raw（サーバーの pages.py と同じ） */
export function rawPageBody(text: string, page: number, lang: Lang = ""): string {
  const forms = LANGS[lang] ?? LANGS[""];
  const markers = [...text.matchAll(new RegExp(forms.raw.source, "gm"))];
  if (!markers.length) return page === 0 ? text.trim() : "";
  if (page === 0) return text.slice(0, markers[0].index).trim();
  const i = markers.findIndex((m) => markerOf(forms, m.groups ?? {}).n === page);
  if (i < 0) return "";
  const start = markers[i].index! + markers[i][0].length;
  const end = i + 1 < markers.length ? markers[i + 1].index : text.length;
  return text.slice(start, end).trim();
}
