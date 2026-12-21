// format.ts のテスト。読み上げで実際に聞く文の形を守る。
// 動かし方：docker compose exec -T frontend npm test
import { describe, expect, it } from "vitest";
import {
  applyReadingStyle,
  formsOf,
  registerLanguage,
  formatDuration,
  formatSize,
  pageBlocks,
  pageUnit,
  rawPageBody,
  splitPages,
  suffixOf,
  textSegments,
  truncateMiddle,
} from "./format";

// 保存している本文の形（サーバーが返すもの）。図の説明は［図：…］、区切りの行は「Nページ目（全Mページ）」
const RAW = [
  "1ページ目（全2ページ）",
  "",
  "見出し",
  "",
  "本文。",
  "［図：棒グラフ。売上が伸びている。］",
  "",
  "2ページ目（全2ページ）",
  "",
  "［写真：犬］",
  "",
].join("\n");

const WORDS = [
  "1ページ目、全2ページ中。",
  "見出し",
  "本文。",
  "図の説明：棒グラフ。売上が伸びている。図の説明ここまで。",
  "",
  "2ページ目。",
  "写真の説明：犬。",
].join("\n");

describe("applyReadingStyle：ことばで示す", () => {
  it("図の説明・区切りの行をことばにし、空行はページの境目にだけ残す", () => {
    expect(applyReadingStyle(RAW, "words")).toBe(WORDS);
  });

  it("説明が一文なら「ここまで」を付けない。二文以上なら付ける", () => {
    expect(applyReadingStyle("［写真：犬］", "words")).toBe("写真の説明：犬。");
    expect(applyReadingStyle("［表：二列。三行。］", "words")).toBe("表の説明：二列。三行。表の説明ここまで。");
  });

  it("全体の数は最初の区切りの行にだけ付ける（枚でも同じ）", () => {
    const raw = "1枚目（全3枚）\nA\n2枚目（全3枚）\nB\n3枚目（全3枚）\nC";
    expect(applyReadingStyle(raw, "words")).toBe("1枚目、全3枚中。\nA\n\n2枚目。\nB\n\n3枚目。\nC");
  });

  it("「：」のないかっこや、種類名が長いものは図の説明として扱わない", () => {
    const raw = "［注意］と［とても長い種類の名前です：中身］";
    expect(applyReadingStyle(raw, "words")).toBe(raw);
  });

  it("区切りの行に見えても、行の途中にあるものは置き換えない", () => {
    const raw = "これは1ページ目（全2ページ）の話。";
    expect(applyReadingStyle(raw, "words")).toBe(raw);
  });
});

describe("applyReadingStyle：記号で囲む", () => {
  it("図の説明はかっこのまま。区切りの行は最初だけ全体の数を付ける", () => {
    expect(applyReadingStyle(RAW, "symbols")).toBe(
      [
        "1ページ目（全2ページ）",
        "見出し",
        "本文。",
        "［図：棒グラフ。売上が伸びている。］",
        "",
        "2ページ目",
        "［写真：犬］",
      ].join("\n"),
    );
  });

  it("空白だけの行も空行として取り除く", () => {
    expect(applyReadingStyle("A\n \u3000\t\nB", "symbols")).toBe("A\nB");
  });
});

describe("表示用のテキストを分ける", () => {
  it("splitPages：区切りの行ごとのまとまり", () => {
    expect(splitPages(WORDS)).toEqual([
      { number: 1, text: "1ページ目、全2ページ中。\n見出し\n本文。\n図の説明：棒グラフ。売上が伸びている。図の説明ここまで。" },
      { number: 2, text: "2ページ目。\n写真の説明：犬。" },
    ]);
  });

  it("splitPages：記号の形の区切りの行も分かる", () => {
    const shown = applyReadingStyle(RAW, "symbols");
    expect(splitPages(shown).map((b) => b.number)).toEqual([1, 2]);
  });

  it("textSegments：区切りの行とそれ以外。前後の改行は落とす", () => {
    expect(textSegments(WORDS)).toEqual([
      { text: "1ページ目、全2ページ中。", page: 1 },
      { text: "見出し\n本文。\n図の説明：棒グラフ。売上が伸びている。図の説明ここまで。", page: null },
      { text: "2ページ目。", page: 2 },
      { text: "写真の説明：犬。", page: null },
    ]);
  });

  it("pageBlocks：ページごと。区切りの前の部分は 0、中身が空のページも残す", () => {
    const shown = applyReadingStyle("はじめに\n1ページ目（全2ページ）\n2ページ目（全2ページ）\n本文", "words");
    expect(pageBlocks(textSegments(shown))).toEqual([
      { page: 0, marker: null, text: "はじめに" },
      { page: 1, marker: "1ページ目、全2ページ中。", text: "" },
      { page: 2, marker: "2ページ目。", text: "本文" },
    ]);
  });
});

describe("rawPageBody：手で直す欄に入れる 1 ページ分", () => {
  it("区切りの行を除いた中身を、保存している形のまま返す", () => {
    expect(rawPageBody(RAW, 1)).toBe("見出し\n\n本文。\n［図：棒グラフ。売上が伸びている。］");
    expect(rawPageBody(RAW, 2)).toBe("［写真：犬］");
  });

  it("ないページは空。区切りの前の部分は 0", () => {
    expect(rawPageBody(RAW, 3)).toBe("");
    expect(rawPageBody(RAW, 0)).toBe("");
    expect(rawPageBody("前書き\n1ページ目（全1ページ）\n本文", 0)).toBe("前書き");
  });

  it("区切りのない文書は、0 で全体", () => {
    expect(rawPageBody("全文\n", 0)).toBe("全文");
    expect(rawPageBody("全文", 1)).toBe("");
  });
});

describe("小さな整形", () => {
  it("拡張子と単位", () => {
    expect(suffixOf("a.PPTX")).toBe(".pptx");
    expect(suffixOf("noext")).toBe("");
    expect(pageUnit("slides.pptx")).toBe("枚");
    expect(pageUnit("doc.pdf")).toBe("ページ");
  });

  it("ファイルの大きさ", () => {
    expect(formatSize(100)).toBe("1 KB");
    expect(formatSize(1536 * 1024)).toBe("1.5 MB");
  });

  it("かかった時間", () => {
    expect(formatDuration(45)).toBe("45秒");
    expect(formatDuration(133)).toBe("2分13秒");
    expect(formatDuration(120)).toBe("2分");
    expect(formatDuration(3900)).toBe("1時間5分");
    expect(formatDuration(3600)).toBe("1時間");
  });

  it("真ん中を省いても、長さを守り、拡張子は残す", () => {
    const name = "01 ハンドブック小学校4~6年生向け.txt";
    const short = truncateMiddle(name, 15);
    expect(short).toHaveLength(15);
    expect(short).toContain("…");
    expect(short.endsWith(".txt")).toBe(true);
    expect(truncateMiddle("短い.txt", 15)).toBe("短い.txt");
  });
});

describe("翻訳の版", () => {
  const EN = "Slide 1 of 2\n\n[Figure: A cat. It sleeps.]\n\n\nSlide 2 of 2\n\nBody two\n";
  const ZH = "第1页（共2页）\n\n［图：猫。它在睡觉。］\n\n\n第2页（共2页）\n\n正文\n";
  const EASY = "1枚目（全部で2枚）\n\n［図：ねこ］\n\n\n2枚目（全部で2枚）\n\n本文\n";

  it("英語：ことばで示す", () => {
    expect(applyReadingStyle(EN, "words", "en")).toBe(
      "Slide 1 of 2.\nFigure description: A cat. It sleeps. End of figure description.\n\nSlide 2.\nBody two",
    );
  });

  it("英語：記号で囲む", () => {
    expect(applyReadingStyle(EN, "symbols", "en")).toBe(
      "Slide 1 of 2\n[Figure: A cat. It sleeps.]\n\nSlide 2\nBody two",
    );
  });

  it("中国語：ことばで示す", () => {
    expect(applyReadingStyle(ZH, "words", "zh-Hans")).toBe(
      "第1页，共2页。\n图的说明：猫。它在睡觉。图的说明结束。\n\n第2页。\n正文",
    );
  });

  it("やさしい日本語：ことばで示す", () => {
    expect(applyReadingStyle(EASY, "words", "ja-easy")).toBe("1枚目、全部で2枚。\n図の説明：ねこ。\n\n2枚目。\n本文");
  });

  it("翻訳の区切りの行でページに分ける", () => {
    for (const style of ["words", "symbols"] as const) {
      for (const [text, lang] of [
        [EN, "en"],
        [ZH, "zh-Hans"],
        [EASY, "ja-easy"],
      ] as const) {
        const pages = pageBlocks(textSegments(applyReadingStyle(text, style, lang), lang)).map((b) => b.page);
        expect(pages).toEqual([1, 2]);
      }
    }
  });

  it("翻訳の版から 1 ページ分を取り出す", () => {
    expect(rawPageBody(EN, 2, "en")).toBe("Body two");
    expect(rawPageBody(ZH, 2, "zh-Hans")).toBe("正文");
    expect(rawPageBody(EASY, 1, "ja-easy")).toBe("［図：ねこ］");
  });

  it("原文の形は翻訳の版の区切りと取り違えない", () => {
    expect(pageBlocks(textSegments(applyReadingStyle(EN, "words", ""), "")).map((b) => b.page)).toEqual([0]);
  });
});

describe("原文の区切りの形", () => {
  it("本文から見分ける", () => {
    expect(formsOf("Slide 1 of 2\n\nBody\n")).toBe("en");
    expect(formsOf("第1页（共2页）\n\n正文\n")).toBe("zh-Hans");
    expect(formsOf("1ページ目（全2ページ）\n\n本文\n")).toBe("");
    expect(formsOf("区切りのない本文")).toBe("");
  });
});

describe("名前で指定した言語", () => {
  registerLanguage({
    code: "th",
    label: "タイ語",
    page: "หน้า {n} จาก {total}",
    slide: "สไลด์ {n} จาก {total}",
    figure: "ภาพ",
  });
  const text = "สไลด์ 1 จาก 2\n\nก\n\n[ภาพ: แมว]\n\n\nสไลด์ 2 จาก 2\n\nข\n";

  it("いつも記号で囲む形で出す（区切りの行は全体の数を付けたまま）", () => {
    expect(applyReadingStyle(text, "words", "th")).toBe(
      "สไลด์ 1 จาก 2\nก\n[ภาพ: แมว]\n\nสไลด์ 2 จาก 2\nข",
    );
  });

  it("区切りの行で分け、ページの中身を取り出せる", () => {
    const shown = applyReadingStyle(text, "symbols", "th");
    expect(textSegments(shown, "th").filter((s) => s.page !== null).map((s) => s.page)).toEqual([1, 2]);
    expect(rawPageBody(text, 2, "th")).toBe("ข");
  });
});
