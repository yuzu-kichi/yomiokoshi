// 料金の内訳の表。言語ごとに、版ごとの料金と使用トークン数を並べる。
// 版の料金は、その版を作ったときの料金（変換・チャット・翻訳。手で直した版は 0 円）。
// 版を作らなかったチャット（質問だけなど）は、言語ごとに 1 行にまとめる。

import type { Cost, DocumentDetail, VersionInfo } from "./api";
import { formatJpy, LANG_ORDER, LANGS, truncate, type Lang } from "./format";

type Amount = {
  usd: number;
  jpy: number;
  input: number; // キャッシュの読み書きを含む
  output: number;
};

type Row = { label: string; how: string; amount: Amount };

export type LangCosts = { lang: Lang; label: string; rows: Row[]; subtotal: Amount };

const ZERO: Amount = { usd: 0, jpy: 0, input: 0, output: 0 };

function amountOf(c: Cost | null | undefined): Amount {
  if (!c) return ZERO;
  return {
    usd: c.usd,
    jpy: c.jpy,
    input: c.input_tokens + c.cache_read_tokens + c.cache_write_tokens,
    output: c.output_tokens,
  };
}

function add(a: Amount, b: Amount): Amount {
  return {
    usd: a.usd + b.usd,
    jpy: a.jpy + b.jpy,
    input: a.input + b.input,
    output: a.output + b.output,
  };
}

/** 文書の料金を、言語ごと・版ごとに分ける。modelLabel はモデルの id を画面の名前にするもの */
export function costsByLanguage(doc: DocumentDetail, modelLabel: (id: string | null | undefined) => string): LangCosts[] {
  const result: LangCosts[] = [];
  // 決まった言語のあとに、名前で指定した言語（版のある順）
  const order = [...LANG_ORDER, ...doc.versions.map((v) => v.lang)].filter((l, i, all) => all.indexOf(l) === i);
  for (const lang of order) {
    const versions = doc.versions.filter((v) => v.lang === lang).sort((a, b) => a.number - b.number);
    if (!versions.length) continue;
    const messages = doc.messages.filter((m) => m.cost && (m.base_lang ?? "") === lang);
    const rows: Row[] = versions.map((v) => versionRow(v, doc, messages, modelLabel));
    if (lang === "" && doc.lang_cost) {
      rows.push({
        label: "言語の判定",
        how: `原文の言語（${modelLabel(doc.lang_cost.model)}）`,
        amount: amountOf(doc.lang_cost),
      });
    }
    if (lang === "") {
      // 「ほかの言語」で名前を確かめた分（版にはならないので、原文のところに出す。残りの変換の分は、その版の行に出す）
      for (const c of doc.extra_costs.filter((c) => c.kind === "language_name")) {
        rows.push({
          label: "言語の確認",
          how: `「${truncate(c.note, 12)}」（${modelLabel(c.cost.model)}）`,
          amount: amountOf(c.cost),
        });
      }
    }
    const questions = messages.filter((m) => m.created_version === null);
    if (questions.length) {
      rows.push({
        label: "版を作らなかったチャット",
        how: `質問など ${questions.length} 回`,
        amount: questions.map((m) => amountOf(m.cost)).reduce(add, ZERO),
      });
    }
    result.push({ lang, label: LANGS[lang]?.label ?? lang, rows, subtotal: rows.map((r) => r.amount).reduce(add, ZERO) });
  }
  // 音声ファイルは、言語とは別のまとまりにする（作った順。何の音声かは note に書いてある）
  const speech = doc.extra_costs.filter((c) => c.kind === "speech");
  if (speech.length) {
    const rows: Row[] = speech.map((c, i) => ({
      label: `${i + 1}回目`,
      how: `${c.note}（${modelLabel(c.cost.model)}）`,
      amount: amountOf(c.cost),
    }));
    result.push({ lang: "speech", label: "音声ファイル", rows, subtotal: rows.map((r) => r.amount).reduce(add, ZERO) });
  }
  return result;
}

function versionRow(
  v: VersionInfo,
  doc: DocumentDetail,
  messages: DocumentDetail["messages"],
  modelLabel: (id: string | null | undefined) => string,
): Row {
  const label = `第${v.number}版`;
  if (v.origin === "convert") {
    return { label, how: `変換（${modelLabel(doc.conversion_cost.model)}）`, amount: amountOf(doc.conversion_cost) };
  }
  if (v.origin === "edit") return { label, how: `${v.instruction ?? ""}を手で修正`, amount: { ...ZERO } };
  if (v.origin === "translate") {
    return {
      label,
      how: `原文の第${v.parent_number}版から作成（${modelLabel(v.cost?.model)}）`,
      amount: amountOf(v.cost),
    };
  }
  if (v.origin === "rest") {
    // 翻訳の残りは、その版に料金が付く。変換の残りは extra_costs（convert_rest）に、作った順に残る
    const restVersions = doc.versions.filter((x) => x.origin === "rest" && !x.lang).sort((a, b) => a.number - b.number);
    const cost = v.lang
      ? v.cost
      : doc.extra_costs.filter((c) => c.kind === "convert_rest")[restVersions.findIndex((x) => x.id === v.id)]?.cost;
    return {
      label,
      how: `残りの${v.instruction ?? ""}を${v.lang ? "翻訳" : "変換"}（${modelLabel(cost?.model)}）`,
      amount: amountOf(cost),
    };
  }
  const cost = messages.find((m) => m.created_version === v.number)?.cost;
  return {
    label,
    how: `チャット「${truncate(v.instruction ?? "", 20)}」（${modelLabel(cost?.model)}）`,
    amount: amountOf(cost),
  };
}

const tokens = (n: number) => n.toLocaleString("ja-JP");

export function yen(a: Amount) {
  if (a.jpy === 0 && a.input === 0) return "0 円";
  const text = `約 ${formatJpy(a.jpy)} 円`;
  return text;
}

/** その版を作ったモデル（models.yaml の id）。手で直した版は、もとにした版のモデル */
export function versionModel(doc: DocumentDetail, v: VersionInfo | undefined): string | undefined {
  for (let i = 0; v && i < doc.versions.length; i++) {
    if (v.origin === "convert") return doc.conversion_cost.model;
    if (v.origin === "translate") return v.cost?.model;
    if (v.origin === "chat") {
      const number = v.number;
      const lang = v.lang;
      return doc.messages.find((m) => m.created_version === number && (m.base_lang ?? "") === lang)?.cost?.model;
    }
    const parent: VersionInfo | undefined = doc.versions.find((p) => p.lang === v!.lang && p.number === v!.parent_number);
    v = parent;
  }
  return undefined;
}

export default function CostTable({ langs, rate }: { langs: LangCosts[]; rate: number }) {
  const total = langs.map((l) => l.subtotal).reduce(add, ZERO);
  return (
    <div className="cost-table-wrap">
      <table className="cost-table">
        <caption>料金の内訳（言語・版ごと）</caption>
        <thead>
          <tr>
            <th scope="col">版</th>
            <th scope="col">作り方</th>
            <th scope="col" className="num">
              入力トークン
            </th>
            <th scope="col" className="num">
              出力トークン
            </th>
            <th scope="col" className="num">
              料金
            </th>
          </tr>
        </thead>
        {langs.map((l) => (
          <tbody key={l.lang || "source"}>
            <tr className="cost-lang">
              <th scope="rowgroup" colSpan={2}>
                {l.label}
              </th>
              <td className="num">{tokens(l.subtotal.input)}</td>
              <td className="num">{tokens(l.subtotal.output)}</td>
              <td className="num">小計 {yen(l.subtotal)}</td>
            </tr>
            {l.rows.map((r) => (
              <tr key={r.label}>
                <th scope="row">{r.label}</th>
                <td>{r.how}</td>
                <td className="num">{tokens(r.amount.input)}</td>
                <td className="num">{tokens(r.amount.output)}</td>
                <td className="num">{yen(r.amount)}</td>
              </tr>
            ))}
          </tbody>
        ))}
        <tfoot>
          <tr>
            <th scope="row" colSpan={2}>
              合計
            </th>
            <td className="num">{tokens(total.input)}</td>
            <td className="num">{tokens(total.output)}</td>
            <td className="num">
              {yen(total)}（{total.usd.toFixed(4)} ドル）
            </td>
          </tr>
        </tfoot>
      </table>
      <p className="cost-table-note">
        入力トークンは、キャッシュから読んだ分と書き込んだ分を含みます。円は 1 ドル {rate} 円で換算した目安です。
      </p>
    </div>
  );
}
