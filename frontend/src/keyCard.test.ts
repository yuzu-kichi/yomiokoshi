// API キーの案内のテスト。使えるキーがあるのに案内が残らないことと、直し方の案内が合っていることを守る。
import { describe, expect, it } from "vitest";
import type { KeyStatus, ProviderKey } from "./api";
import { keyCard } from "./keyCard";

const keys = (anthropic: KeyStatus, openai: KeyStatus, gemini: KeyStatus): ProviderKey[] =>
  [
    { provider: "anthropic", label: "Anthropic", status: anthropic, in_use: true, hint: null },
    { provider: "openai", label: "OpenAI", status: openai, in_use: false, hint: null },
    { provider: "gemini", label: "Google", status: gemini, in_use: false, hint: null },
  ];

describe("keyCard", () => {
  it("Google のキーだけでも、Gemini を選んでいれば案内しない", () => {
    expect(keyCard(keys("missing", "missing", "ok"), "gemini", true)).toBeNull();
  });
  it("確かめているあいだと、モデルの一覧を取る前は案内しない", () => {
    expect(keyCard("checking", "anthropic", true)).toBeNull();
    expect(keyCard(keys("missing", "missing", "missing"), undefined, true)).toBeNull();
  });
  it("キーが 1 つもなければ、どの会社のキーでもよいことと、登録のしかたを案内する", () => {
    const none = keys("missing", "missing", "missing");
    expect(keyCard(none, "anthropic", true)?.message).toBe(
      "変換には、Anthropic・OpenAI・Google のいずれかの API キーが必要です。",
    );
    expect(keyCard(none, "anthropic", true)?.hint).toContain("「キーを登録」");
    expect(keyCard(none, "anthropic", false)?.hint).toContain("install.sh --key");
  });
  it("無効・確認不可は、選んでいるモデルの会社の名前で案内する", () => {
    // 使えるキーがないときは、先頭のモデル（Anthropic）が選ばれている
    const card = keyCard(keys("missing", "missing", "invalid"), "anthropic", true);
    expect(card?.provider).toBe("gemini");
    expect(card?.message).toContain("Google AI Studio");
    expect(keyCard(keys("ok", "ok", "unknown"), "gemini", true)?.message).toContain("Google が一時的に");
    expect(keyCard("failed", "gemini", true)?.status).toBe("unknown");
  });
});
