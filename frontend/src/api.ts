// バックエンド（backend/api.py）の型と呼び出し。

export type Cost = {
  model: string;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  requests: number;
  usd: number;
  jpy: number;
  usd_jpy_rate: number;
  batch?: boolean; // ゆっくり変換（Batch API、半額）で払ったか
};

/** 呼び方（API の従量課金など） */
export type Provider = "api";

/** これまでの変換の一覧の 1 件 */
export type DocumentSummary = {
  id: number;
  source_name: string;
  filename: string;
  pages: number | null;
  page_unit: string; // 「ページ」か「枚」
  has_thumbnail: boolean;
  has_original: boolean; // 元の入力ファイルを取り出せるか
  conversion_seconds: number | null; // 変換にかかった時間。ゆっくり変換は送ってから保存まで。記録前の文書は null
  created_at: string;
  updated_at: string;
  version_count: number;
  current_version: number; // 使う版の番号
  total_usd: number;
  total_jpy: number;
};

export type VersionInfo = {
  id: number;
  number: number;
  origin: "convert" | "chat" | "edit"; // edit：手で修正
  instruction: string | null;
  parent_number: number | null;
  chars: number;
  created_at: string;
};

export type Message = {
  id: number;
  role: "user" | "assistant";
  content: string;
  base_version: number | null; // どの版に対するやりとりか
  created_version: number | null; // この返事で作った版
  cost: Cost | null;
  created_at: string;
};

export type DocumentDetail = DocumentSummary & {
  conversion_cost: Cost;
  chat_usd: number;
  chat_jpy: number;
  current_version_id: number;
  text: string; // 使う版の本文
  versions: VersionInfo[];
  messages: Message[];
  page_images: number[]; // 元のページの画像がある番号（本文の「3ページ目」「5枚目」と同じ番号）
};

export type ConvertResponse = { document: DocumentDetail; cost: Cost };
export type ChatResponse = { reply: string; changed: boolean; document: DocumentDetail; cost: Cost };

/** API のエラー。status で原因を見分ける（402 は API のクレジット残高切れ） */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

export const isCreditExhausted = (err: unknown) => err instanceof ApiError && err.status === 402;

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) {
    const detail = await res.json().catch(() => null);
    const message = typeof detail?.detail === "string" ? detail.detail : `エラー ${res.status}`;
    throw new ApiError(message, res.status);
  }
  return res.json();
}

function json(method: string, body: unknown): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

/** 変換する。jobId を付けると、変換中に getProgress で進み具合を見られる */
export function convertFile(file: File, jobId: string | undefined, provider: Provider, model: string | undefined) {
  const body = new FormData();
  body.append("file", file);
  if (jobId) body.append("job_id", jobId);
  body.append("provider", provider);
  if (model) body.append("model", model);
  return request<ConvertResponse>("/api/convert", { method: "POST", body });
}

/** 変換する前の費用の見積もり（Claude は呼ばないので料金はかからない） */
export type Estimate = {
  pages: number | null;
  chars: number;
  chars_source: "embedded" | "ocr" | "mixed" | "text";
  ocr_sampled: number;
  requests: number;
  usd_low: number;
  usd_high: number;
  jpy_low: number;
  jpy_high: number;
  /** モデルごとの料金の幅（上の値は既定のモデルのもの） */
  by_model: Record<string, { usd_low: number; usd_high: number; jpy_low: number; jpy_high: number }>;
};

export function estimateFile(file: File, jobId: string, signal?: AbortSignal) {
  const body = new FormData();
  body.append("file", file);
  body.append("job_id", jobId);
  return request<Estimate>("/api/estimate", { method: "POST", body, signal });
}

/** 変換の進み具合。stages は工程の名前、current はいまの工程の番号 */
export type Progress = {
  stages: string[];
  current: number;
  done: number | null;
  total: number | null;
  unit: string;
};

export const getProgress = (jobId: string) => request<Progress>(`/api/progress/${encodeURIComponent(jobId)}`);

export const listDocuments = () => request<DocumentSummary[]>("/api/documents");

export const getDocument = (id: number) => request<DocumentDetail>(`/api/documents/${id}`);

export const setCurrentVersion = (id: number, versionId: number) =>
  request<DocumentDetail>(`/api/documents/${id}/current-version`, json("PUT", { version_id: versionId }));

export const sendChat = (id: number, instruction: string, versionId: number, provider: Provider, model: string | undefined) =>
  request<ChatResponse>(`/api/documents/${id}/chat`, json("POST", { instruction, version_id: versionId, provider, model }));

/** 1 ページ分を手で直す（page 0 は最初の区切りより前、区切りのない文書では全文）。LLM は呼ばない */
export const editPage = (id: number, page: number, text: string, versionId: number) =>
  request<DocumentDetail>(`/api/documents/${id}/pages/${page}/text`, json("PUT", { text, version_id: versionId }));

/** サーバーの設定 */
/** 画面で選べるモデル（いちばん上が既定） */
/** batch：ゆっくり変換（Batch、半額）が使えるか */
export type ModelInfo = { id: string; label: string; provider: string; batch: boolean };
/** keys_editable：画面から API キーを変えられるか（LAN に公開しているときは変えられない） */
export const getConfig = () => request<{ models: ModelInfo[]; keys_editable: boolean }>("/api/config");

/** API キーが使えるか（料金はかからない。クレジットの残高までは分からない） */
export type KeyStatus = "ok" | "missing" | "invalid" | "unknown";
/** 会社ごとの API キーの状態（キーそのものは返ってこない）。in_use は、いま変換に使う会社か */
export interface ProviderKey {
  provider: string;
  label: string;
  status: KeyStatus;
  in_use: boolean;
  hint: string | null; // キーの頭と下 4 桁（例：sk-ant-…AbCd）。入っていなければ null
}
export const getKeyStatuses = () => request<ProviderKey[]>("/api/keys");
/** API キーを入れ直す。サーバーが確かめて、通ったものだけ保存する。答えは新しい状態の一覧 */
export const saveKey = (provider: string, key: string) =>
  request<ProviderKey[]>(`/api/keys/${provider}`, json("PUT", { key }));

// 削除した文書の番号は使い回されることがあるので、作成日時を付けて古い画像のキャッシュを使わないようにする
export const thumbnailUrl = (id: number, createdAt: string) =>
  `/api/documents/${id}/thumbnail?v=${encodeURIComponent(createdAt)}`;

/** 変換結果を、すべての版・やりとりと一緒に削除する（元に戻せない） */
export async function deleteDocument(id: number) {
  const res = await fetch(`/api/documents/${id}`, { method: "DELETE" });
  if (!res.ok && res.status !== 404) throw new Error(`エラー ${res.status}`);
}

/** 元のページの画像。番号が使い回されても古い画像を出さないよう、文書の作成日時を付ける */
export const pageImageUrl = (id: number, number: number, createdAt: string) =>
  `/api/documents/${id}/pages/${number}?v=${encodeURIComponent(createdAt)}`;

export const originalUrl = (id: number, createdAt: string) =>
  `/api/documents/${id}/original?v=${encodeURIComponent(createdAt)}`;

/** 進み具合を問い合わせるための番号。LAN の http では crypto.randomUUID が使えないので、時刻と乱数で作る */
export const newJobId = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

/** ゆっくり変換（Batch API、料金は半分）の仕事 */
export type Job = {
  id: string;
  source_name: string;
  status: "preparing" | "waiting" | "saving" | "done" | "error" | "canceled";
  total: number | null; // Claude に頼んだ数（ページ・区切り）
  done: number; // 返事が来た数
  error: string | null;
  document_id: number | null;
  created_at: string;
  progress: Progress | null; // 準備中の進み具合
  model: string | null; // 頼んだモデル（models.yaml の id）
};

/** ゆっくり変換 1 件（終わったものは document_id で結果を開ける） */
export const getJob = (id: string) => request<Job>(`/api/jobs/${encodeURIComponent(id)}`);

/** ゆっくり変換を始める。準備をして送ったら、あとはサーバーが終わるのを待って保存する */
export function startJob(file: File, jobId: string, model: string | undefined) {
  const body = new FormData();
  body.append("file", file);
  body.append("job_id", jobId);
  if (model) body.append("model", model);
  return request<Job>("/api/jobs", { method: "POST", body });
}

export const listJobs = () => request<Job[]>("/api/jobs");

/** 取り消す（失敗したものは一覧から消す） */
export async function cancelJob(id: string) {
  const res = await fetch(`/api/jobs/${encodeURIComponent(id)}`, { method: "DELETE" });
  if (!res.ok && res.status !== 404) throw new Error(`エラー ${res.status}`);
}
