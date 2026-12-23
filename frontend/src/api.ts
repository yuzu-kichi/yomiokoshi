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
  translation_names: string[]; // 翻訳のある言語の名前（英語・やさしい日本語など）
  has_audio: boolean; // どれかの版に音声ファイルがあるか
};

export type VersionInfo = {
  id: number;
  lang: string; // 言語。原文は空文字、翻訳は en・zh-Hans・ja-easy。番号は言語ごとに数える
  number: number;
  origin: "convert" | "chat" | "edit" | "translate" | "rest"; // edit：手で修正、translate：原文から翻訳、rest：残りのページの変換
  instruction: string | null;
  parent_number: number | null;
  parent_lang: string | null; // もとにした版の言語
  cost: Cost | null; // その版を作ったときの料金（翻訳の版だけ）
  chars: number;
  created_at: string;
};

export type Message = {
  id: number;
  role: "user" | "assistant";
  content: string;
  base_version: number | null; // どの版に対するやりとりか
  base_lang: string | null; // その版の言語
  created_version: number | null; // この返事で作った版
  cost: Cost | null;
  created_at: string;
};

/** 翻訳の言語ごとの、使う版と本文 */
export type Translation = { lang: string; current_version_id: number; current_version: number; text: string };

export type DocumentDetail = DocumentSummary & {
  conversion_cost: Cost;
  chat_usd: number;
  chat_jpy: number;
  translation_usd: number; // 翻訳の料金の合計
  translation_jpy: number;
  current_version_id: number;
  text: string; // 使う版の本文（原文）
  versions: VersionInfo[]; // すべての言語の版
  translations: Translation[];
  source_lang: string; // 原文の言語（ja・en・zh-Hans・zh-Hant・ko・other）
  source_lang_detected: boolean; // LLM で判定したか（false なら文字の種類からの推定）
  lang_cost: Cost | null; // 原文の言語の判定の料金
  messages: Message[];
  page_images: number[]; // 元のページの画像がある番号（本文の「3ページ目」「5枚目」と同じ番号）
  extra_costs: ExtraCost[]; // 版にならない LLM の呼び出し（言語の名前の確認）の料金
  languages: CustomLanguage[]; // この文書の版にある、名前で指定した言語
  rests: RestInfo[]; // 途中までで保存した版の、まだ変換（翻訳）していないページ（言語ごとに 1 つ）
  audio: AudioInfo[]; // 音声ファイルのある版と、音声を作っている途中の版（版ごとに 1 つ）
};

/** 版の音声ファイル（MP3）と、それを作る仕事 */
export type AudioInfo = {
  version_id: number;
  seconds: number | null; // 音声の長さ（秒）。まだファイルがなければ null
  bytes: number | null;
  missing: number; // まだ音声にしていない区切りの数（途中で終えたとき）
  model: string | null; // 作ったモデル（models.yaml の id）
  created_at: string | null;
  job_id: string | null; // 作っている途中・止まっている・途中で終えた仕事
  status: Job["status"] | null; // done なら、残りを音声にできる
  remaining_jpy: number | null; // 残りの音声ファイル作成の見込みの高い方
};

/** 途中までで保存した文書の、まだ変換していないページ */
export type RestInfo = {
  lang: string; // どの言語の版か（原文は空文字）
  job_id: string;
  status: Job["status"]; // done なら残りを変換できる。ほかは、いま変換している途中
  remaining: number;
  remaining_jpy: number | null; // 残りを変換する見込みの高い方（終わったページの平均から）
};

/** 名前で指定した翻訳の言語（タイ語など）。区切りの行の形は {n}（番号）と {total}（全体の数）を含む */
export type CustomLanguage = { code: string; label: string; page: string; slide: string; figure: string };

export type ExtraCost = { kind: string; note: string; cost: Cost; created_at: string };

export type LanguageNameResult = {
  status: "known" | "unknown" | "ambiguous";
  code: string | null; // known のとき、翻訳に使う言語
  language: CustomLanguage | null; // 名前で指定した言語のとき、その形
  candidates: string[]; // ambiguous のときの候補
  cost: Cost | null; // LLM で確かめたときの料金（前に確かめた名前なら null）
  document: DocumentDetail;
};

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

/** 変換を始める（通常の変換）。サーバーが裏で進め、ページを閉じても続く。
 * 進み具合は getProgress、状態と保存した文書は getJob で見る。同じファイルを変換中なら 423（allowDuplicate で続ける）。
 * limitJpy は承知した額（円）。これを超えそうになったら一時停止（paused）する。null なら上限なし */
export function startConvert(
  file: File,
  jobId: string,
  provider: Provider,
  model: string | undefined,
  limitJpy: number | null,
  allowDuplicate = false,
) {
  const body = new FormData();
  body.append("file", file);
  body.append("job_id", jobId);
  body.append("provider", provider);
  if (model) body.append("model", model);
  if (limitJpy !== null) body.append("limit_jpy", String(limitJpy));
  if (allowDuplicate) body.append("allow_duplicate", "true");
  return request<Job>("/api/convert/start", { method: "POST", body });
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

/** 原文の言語を直す（判定が外れたとき）。LLM は呼ばない */
export const setSourceLang = (id: number, lang: string) =>
  request<DocumentDetail>(`/api/documents/${id}/source-lang`, json("PUT", { lang }));

export const setCurrentVersion = (id: number, versionId: number) =>
  request<DocumentDetail>(`/api/documents/${id}/current-version`, json("PUT", { version_id: versionId }));

export const sendChat = (
  id: number,
  instruction: string,
  versionId: number,
  provider: Provider,
  model: string | undefined,
) =>
  request<ChatResponse>(`/api/documents/${id}/chat`, json("POST", { instruction, version_id: versionId, provider, model }));

/** チャット 1 回の料金の見積もり（LLM は呼ばない）。jpy_high は返事がいちばん長い場合で、実際の料金はこれを超えない */
export type ChatEstimate = { model: string; usd_low: number; usd_high: number; jpy_low: number; jpy_high: number };

export const estimateChat = (id: number, versionId: number, model: string | undefined, signal?: AbortSignal) =>
  request<ChatEstimate>(`/api/documents/${id}/chat/estimate`, {
    ...json("POST", { version_id: versionId, model }),
    signal,
  });

/** 1 ページ分を手で直す（page 0 は最初の区切りより前、区切りのない文書では全文）。LLM は呼ばない */
export const editPage = (id: number, page: number, text: string, versionId: number) =>
  request<DocumentDetail>(`/api/documents/${id}/pages/${page}/text`, json("PUT", { text, version_id: versionId }));

/** 翻訳の先の言語を名前で指定する。前に確かめていない名前は、軽いモデルで確かめる（料金がかかる） */
export const nameLanguage = (id: number, name: string, provider: Provider, model: string | undefined) =>
  request<LanguageNameResult>(`/api/documents/${id}/languages`, json("POST", { name, provider, model }));

/** 翻訳の見積もり（LLM は呼ばないので料金はかからない） */
export type TranslateEstimate = {
  lang: string;
  chars: number;
  requests: number;
  usd_low: number;
  usd_high: number;
  jpy_low: number;
  jpy_high: number;
  by_model: Record<string, { usd_low: number; usd_high: number; jpy_low: number; jpy_high: number }>;
};

export const estimateTranslation = (id: number, lang: string, versionId: number, signal?: AbortSignal) =>
  request<TranslateEstimate>(`/api/documents/${id}/translate/estimate`, {
    ...json("POST", { lang, version_id: versionId }),
    signal,
  });

/** 音声ファイルの見積もり（LLM は呼ばないので料金はかからない）。seconds は音声の長さの見込み */
export type SpeechEstimate = {
  chars: number;
  seconds: number;
  requests: number;
  model: string;
  usd_low: number;
  usd_high: number;
  jpy_low: number;
  jpy_high: number;
};

export const estimateSpeech = (id: number, versionId: number, model: string | undefined, signal?: AbortSignal) =>
  request<SpeechEstimate>(`/api/documents/${id}/speech/estimate`, {
    ...json("POST", { version_id: versionId, model }),
    signal,
  });

/** 版を声にして、音声ファイル（MP3）を作り始める。サーバーが裏で進め、ページを閉じても続く。
 * limitJpy は承知した額（円）。これを超えそうになったら一時停止（paused）する。null なら上限なし */
export const startSpeech = (id: number, versionId: number, model: string | undefined, jobId: string, limitJpy: number | null) =>
  request<Job>(
    `/api/documents/${id}/speech/start`,
    json("POST", { version_id: versionId, model, job_id: jobId, limit_jpy: limitJpy }),
  );

/** 版の音声ファイル。作り直しても古いものを出さないよう、作った日時を付ける */
export const audioUrl = (id: number, versionId: number, createdAt: string | null) =>
  `/api/documents/${id}/audio/${versionId}?v=${encodeURIComponent(createdAt ?? "")}`;

/** 原文の版を翻訳して、その言語の新しい版にする。jobId を付けると getProgress で進み具合を見られる */
/** 翻訳を始める。サーバーが裏で進め、ページを閉じても続く。状態は getJob で見る。
 * limitJpy は承知した額（円）。これを超えそうになったら一時停止（paused）する。null なら上限なし */
export const startTranslate = (
  id: number,
  lang: string,
  versionId: number,
  provider: Provider,
  model: string | undefined,
  jobId: string,
  limitJpy: number | null,
) =>
  request<Job>(
    `/api/documents/${id}/translate/start`,
    json("POST", { lang, version_id: versionId, provider, model, job_id: jobId, limit_jpy: limitJpy }),
  );

/** サーバーの設定 */
/** 画面で選べるモデル（いちばん上が既定） */
/** batch：ゆっくり変換（Batch、半額）が使えるか */
export type ModelInfo = { id: string; label: string; provider: string; batch: boolean };
/** keys_editable：画面から API キーを変えられるか（LAN に公開しているときは変えられない） */
/** model_labels：登録されているすべてのモデルの名前（選択肢に出さない軽いモデルなども） */
type Config = {
  models: ModelInfo[];
  keys_editable: boolean;
  model_labels: Record<string, string>;
  /** 偽の LLM（開発用。料金はかからない）。アドレスに ?fake=1 を付けたときだけ選択肢に出す */
  dev_models?: ModelInfo[];
  /** 音声ファイルを作るモデル（なければ null） */
  speech_model?: ModelInfo | null;
  /** 偽の LLM の、音声ファイルを作るモデル（?fake=1 のときに使う） */
  dev_speech_model?: ModelInfo | null;
};
export const getConfig = () => request<Config>("/api/config");

/** API キーが使えるか（料金はかからない。クレジットの残高までは分からない） */
export type KeyStatus = "ok" | "missing" | "invalid" | "unknown";
/** 会社ごとの API キーの状態（キーそのものは返ってこない）。in_use は、既定のモデルの会社か */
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

/** 変換の仕事。mode が now なら通常の変換、batch ならゆっくり変換（Batch API、料金は半分） */
export type Job = {
  id: string;
  source_name: string;
  status: "preparing" | "running" | "paused" | "waiting" | "saving" | "canceling" | "done" | "error" | "canceled";
  total: number | null; // LLM に頼む数（ページ・区切り）
  done: number; // 返事が来た数
  error: string | null;
  document_id: number | null;
  created_at: string;
  progress: Progress | null; // 準備中・変換中の進み具合
  model: string | null; // 頼んだモデル（models.yaml の id）
  mode: "now" | "batch";
  translate_lang: string | null; // 翻訳の仕事なら、その言語（document_id が訳している文書）
  kind?: "convert" | "translate" | "speech"; // 変換・翻訳・音声ファイル
  spent: Cost | null; // ここまでに使った料金（通常の変換で、終わったページの分）
  limit_jpy: number | null; // 承知した額（円）。null なら上限なし
  remaining_jpy: number | null; // まだのページを変換する見込みの高い方（円）
};

/** 一時停止・失敗した変換を続ける。途中までで保存した文書なら、残りのページを変換して新しい版にする。
 * extraJpy は、これから使ってよいと承知した額（円。null なら上限なし） */
export const resumeJob = (id: string, extraJpy: number | null) =>
  request<Job>(`/api/jobs/${encodeURIComponent(id)}/resume`, json("POST", { extra_jpy: extraJpy }));

/** 一時停止・失敗した変換を、終わったページまでで保存する。何も残らなければ null */
export const finishJob = (id: string) =>
  request<Job | null>(`/api/jobs/${encodeURIComponent(id)}/finish`, { method: "POST" });

/** 変換の仕事 1 件（終わったものは document_id で結果を開ける） */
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
