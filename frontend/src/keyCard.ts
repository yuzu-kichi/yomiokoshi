// API キーに問題があるときの案内（画面の上に出すカード）の文
import type { KeyStatus, ProviderKey } from "./api";

const CONSOLES: Record<string, string> = {
  anthropic: "Claude Console",
  openai: "OpenAI の管理画面",
  gemini: "Google AI Studio",
};

export interface KeyCard {
  /** 登録し直してもらう会社。決まらなければ undefined */
  provider: string | undefined;
  status: Exclude<KeyStatus, "ok">;
  title: string;
  message: string;
  hint: string;
}

/** 出す案内。問題がなければ null。provider は、いま選ばれているモデルの会社（キーが使えるモデルが
 * 1 つでもあれば、その会社になっている）。editable は、画面の設定からキーを登録できるか */
export function keyCard(
  keys: ProviderKey[] | "checking" | "failed",
  provider: string | undefined,
  editable: boolean,
): KeyCard | null {
  if (keys === "checking") return null;
  let key = keys === "failed" ? undefined : keys.find((k) => k.provider === provider);
  // 使えるキーが 1 つもなく、入れてあるキーが無効なら、「未設定」ではなくそちらを案内する
  if (key?.status === "missing" && keys !== "failed") key = keys.find((k) => k.status === "invalid") ?? key;
  const status = keys === "failed" ? "unknown" : key?.status;
  if (!status || status === "ok") return null;
  const label = key?.label ?? "LLM プロバイダー";
  const how = editable ? "「キーを登録」を押して、" : "よみおこしのフォルダで bash install.sh --key を実行して、";
  if (status === "missing") {
    const labels = keys === "failed" ? "" : keys.map((k) => k.label).join("・");
    return {
      provider: key?.provider,
      status,
      title: "API キー未設定",
      message: `変換には、${labels} のいずれかの API キーが必要です。`,
      hint: `${how}使う LLM プロバイダーのキーを入れてください。`,
    };
  }
  if (status === "invalid") {
    const place = CONSOLES[key?.provider ?? ""] ?? `${label} の管理画面`;
    return {
      provider: key?.provider,
      status,
      title: "API キー無効",
      message: `${label} のキーが正しくないか、${place}で消されています。`,
      hint: `${place}でキーを確かめてから、${how}キーを入れ直してください。`,
    };
  }
  return {
    provider: key?.provider,
    status,
    title: "API キー確認不可",
    message: `インターネットにつながっていないか、${label} が一時的に使えないようです。`,
    hint: "つながってから「再確認」を押してください。",
  };
}
