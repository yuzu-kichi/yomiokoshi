import React, { useCallback, useEffect, useRef, useState, type DragEvent, type FormEvent, type KeyboardEvent } from "react";
import {
  convertFile,
  deleteDocument,
  editPage,
  ApiError,
  getConfig,
  getKeyStatuses,
  saveKey,
  getDocument,
  isCreditExhausted,
  cancelJob,
  listDocuments,
  listJobs,
  getJob,
  startJob,
  newJobId,
  originalUrl,
  sendChat,
  setCurrentVersion,
  type DocumentDetail,
  type DocumentSummary,
  type Estimate,
  type Job,
  type KeyStatus,
  type ModelInfo,
  type ProviderKey,
  type Provider,
  type VersionInfo,
  type Cost,
} from "./api";
import {
  READING_STYLES,
  applyReadingStyle,
  costLabel,
  formatCost,
  formatDate,
  formatDuration,
  formatJpy,
  formatSize,
  pageBlocks,
  pageUnit,
  rawPageBody,
  suffixOf,
  textSegments,
  truncate,
  truncateMiddle,
  type ReadingStyle,
} from "./format";
import { PAGED_SUFFIXES, useElapsed, useEstimate, useProgress, useTheme, useThumbnail } from "./hooks";
import HistoryList from "./HistoryList";
import JobsList, { type FinishedJob } from "./JobsList";
import PagePanel from "./PagePanel";
import ProgressView from "./ProgressView";
import {
  ArrowIcon,
  ChatIcon,
  CheckIcon,
  DownloadIcon,
  FileIcon,
  SpeakerIcon,
  SpinnerIcon,
  UploadIcon,
  WarningIcon,
  GearIcon,
  MoonIcon,
  SunIcon,
} from "./icons";

type AppError = {
  where: "upload" | "result" | "chat" | "history" | "edit";
  title: string;
  message: string;
  hint?: React.ReactNode;
};

const SUFFIXES = [".pdf", ".pptx", ".docx", ".xlsx", ".html", ".htm", ".png", ".jpg", ".jpeg"];
const ACCEPT = SUFFIXES.join(",");
// サーバー（backend/api.py）の上限と合わせる
const MAX_UPLOAD_MB = 200;
const MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024;
// 変換時間の目安（1 ページあたりの秒数）
const SECONDS_PER_PAGE = [10, 30];

const FORMAT_NAMES: Record<string, string> = {
  ".pdf": "PDF",
  ".pptx": "PowerPoint",
  ".docx": "Word",
  ".xlsx": "Excel",
  ".html": "HTML",
  ".htm": "HTML",
  ".png": "画像",
  ".jpg": "画像",
  ".jpeg": "画像",
};

// 変換できない形式のうち、直し方を案内できるもの
const UNSUPPORTED_HINTS: Record<string, string> = {
  ".key": "Keynote の資料は、PowerPoint（.pptx）か PDF に書き出してから選んでください。",
  ".pages": "Pages の文書は、Word（.docx）か PDF に書き出してから選んでください。",
  ".numbers": "Numbers の表は、Excel（.xlsx）に書き出してから選んでください。",
  ".ppt": "古い PowerPoint の形式です。PowerPoint で開いて .pptx として保存し直してから選んでください。",
  ".doc": "古い Word の形式です。Word で開いて .docx として保存し直してから選んでください。",
  ".xls": "古い Excel の形式です。Excel で開いて .xlsx として保存し直してから選んでください。",
};

const EXAMPLES = ["表をもっと短く", "誤字を直して", "最初に要約を入れて"];
const STEPS = ["ファイル選択", "変換", "確認と修正"];

// 「記号で囲む」の説明。マウスを載せたときと、読み上げで出す
const SYMBOLS_HINT =
  "オンにすると「［図：〜］」「1ページ目（全16ページ）」の形、オフにすると「図の説明：〜。図の説明ここまで。」「1ページ目、全16ページ中。」の形になります。点字ディスプレイで読む人や、記号もすべて読み上げる設定の人向けです。";

function jpyRange(low: number, high: number) {
  return low === high ? `約 ${formatJpy(low)} 円` : `約 ${formatJpy(low)}〜${formatJpy(high)} 円`;
}

/** 見積もりの文。ゆっくり変換（Batch API）は半額。
 *  batchOk：選んだモデルでゆっくり変換が使えるか（使えなければ半額の案内を出さない） */
function estimateText(e: Estimate, urgency: "now" | "batch", provider: Provider, batchOk = true) {
  if (e.jpy_high <= 0) return "費用の見積もり：無料枠で実行するので料金はかかりません。";
  if (!batchOk) return `費用の見積もり：${jpyRange(e.jpy_low, e.jpy_high)}（${e.usd_low.toFixed(3)}〜${e.usd_high.toFixed(3)} ドル）。`;
  if (urgency === "batch")
    return `費用の見積もり：${jpyRange(e.jpy_low / 2, e.jpy_high / 2)}（ゆっくり変換の半額。通常の場合は${jpyRange(e.jpy_low, e.jpy_high)}）。`;
  return `費用の見積もり：${jpyRange(e.jpy_low, e.jpy_high)}（${e.usd_low.toFixed(3)}〜${e.usd_high.toFixed(3)} ドル。ゆっくり変換の場合は半額）。`;
}

/** 変換時間のあとに添える、実行のしかた */
function runNote(c: Cost) {
  if (c.batch) return "（ゆっくり変換）";
  return "";
}

/** 文字数の表示。「1,483 字」 */
function charsLabel(n: number) {
  return `${n.toLocaleString("ja-JP")} 字`;
}

/** 見積もりで数えた文字数。スキャンのページは何ページか読んで推し量るので「約」を付ける */
function estimateChars(e: Estimate) {
  return e.chars_source === "ocr" || e.chars_source === "mixed" ? `約 ${charsLabel(e.chars)}` : charsLabel(e.chars);
}

function estimate(pages: number | undefined, unit: string) {
  if (!pages) return "目安 1ページあたり数十秒";
  const lo = Math.max(1, Math.round((pages * SECONDS_PER_PAGE[0]) / 60));
  const hi = Math.max(lo + 1, Math.ceil((pages * SECONDS_PER_PAGE[1]) / 60));
  return `目安 ${lo}〜${hi}分（${pages}${unit}）`;
}

/** 版の説明。「第3版：「表をもっと短く」で修正（第1版から）」 */
function describeVersion(v: VersionInfo, latest: number) {
  const head = `第${v.number}版${v.number === latest ? "（最新）" : ""}`;
  const chars = `・${charsLabel(v.chars)}`;
  if (v.origin === "convert") return `${head}：変換したもの${chars}`;
  if (v.origin === "edit") return `${head}：${v.instruction ?? ""}を手で修正（第${v.parent_number}版から）${chars}`;
  return `${head}：「${truncate(v.instruction ?? "", 30)}」で修正（第${v.parent_number}版から）${chars}`;
}

/** ダウンロードのファイル名。第 2 版以降は版の番号を付ける */
function downloadName(doc: DocumentDetail) {
  if (doc.current_version === 1) return doc.filename;
  return doc.filename.replace(/\.txt$/, `_第${doc.current_version}版.txt`);
}

function downloadText(filename: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function errorMessage(err: unknown) {
  return err instanceof Error ? err.message : "";
}

// API のクレジット残高が尽きたときの案内。変換・チャットのどちらでも同じ文を出す
const CREDIT_TITLE = "エラー：API のクレジット不足";
const CREDIT_HINT = (
  <>
    <a href="https://platform.claude.com/settings/billing" target="_blank" rel="noreferrer">
      Claude Console<span className="link-note">（新しいタブで開きます）</span>
    </a>
    でチャージしたら、もう一度試してください。これまでの変換結果や版は消えていません。
  </>
);

function ErrorCard({ error }: { error: AppError }) {
  return (
    <div role="alert" className="error-card">
      <WarningIcon />
      <div className="error-body">
        <p className="error-title">{error.title}</p>
        <p className="error-message">{error.message}</p>
        {error.hint && <p className="error-hint">{error.hint}</p>}
      </div>
    </div>
  );
}

// 変換に使う会社の API キーが使えないときの案内（いまは Anthropic）
const KEY_PROBLEMS: Record<Exclude<KeyStatus, "ok">, { title: string; message: string; hint: string }> = {
  missing: {
    title: "API キー未設定",
    message: "このままでは変換できません。",
    hint: "よみおこしのフォルダで bash install.sh --key を実行して、キーを入れてください。",
  },
  invalid: {
    title: "API キー無効",
    message: "キーが正しくないか、Claude Console で消されています。",
    hint: "Claude Console でキーを確かめてから、よみおこしのフォルダで bash install.sh --key を実行して、入れ直してください。",
  },
  unknown: {
    title: "API キー確認不可",
    message: "インターネットにつながっていないか、Anthropic が一時的に使えないようです。",
    hint: "つながってから「再確認」を押してください。",
  },
};
// API キーの頭の文字（入力欄の見本に出す）
const KEY_PREFIXES: Record<string, string> = { anthropic: "sk-ant-", openai: "sk-", gemini: "AIza" };

const KEY_LABELS: Record<KeyStatus, string> = {
  ok: "有効",
  missing: "未設定",
  invalid: "無効",
  unknown: "確認不可",
};

export default function App() {
  const [file, setFile] = useState<File | null>(null);
  const [converting, setConverting] = useState(false);
  const [doc, setDoc] = useState<DocumentDetail | null>(null);
  const [docSource, setDocSource] = useState<File | null>(null); // この画面で変換したときの元ファイル
  const [history, setHistory] = useState<DocumentSummary[] | null>(null);
  // 急ぎ具合：すぐ（今の料金）か、ゆっくり（Batch API、半額）か。選択はブラウザに保存する
  const [urgency, setUrgency] = useState<"now" | "batch">(() =>
    localStorage.getItem("urgency") === "batch" ? "batch" : "now",
  );
  // 結果の欄の「内訳」「版について」を開いているか
  const [infoOpen, setInfoOpen] = useState({ cost: false, version: false });
  // 使うモデル：画面で選べるもの（models.yaml）。選択はブラウザに保存する
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [modelChoice, setModelChoice] = useState(() => localStorage.getItem("model") ?? "");
  // 「使用する版」で古い版まで全部出しているか（ふだんは最新の版と、使っている版だけ）
  const [allVersions, setAllVersions] = useState(false);
  // 右上の歯車の設定（モデルの選択）を開いているか
  const [settingsOpen, setSettingsOpen] = useState(false);
  const settingsButtonRef = useRef<HTMLButtonElement>(null);
  const settingsPanelRef = useRef<HTMLDivElement>(null);
  // ゆっくり変換の一覧
  const [finishedJobs, setFinishedJobs] = useState<FinishedJob[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [busyId, setBusyId] = useState<number | null>(null); // 開いている・削除している最中の文書
  const [switchingVersion, setSwitchingVersion] = useState(false);
  const [instruction, setInstruction] = useState("");
  const [pendingInstruction, setPendingInstruction] = useState<string | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const [error, setError] = useState<AppError | null>(null);
  const [dragging, setDragging] = useState(false);
  const resultHeadingRef = useRef<HTMLHeadingElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const instructionRef = useRef<HTMLTextAreaElement>(null);
  const focusResultRef = useRef(false);
  const thumbnail = useThumbnail(file);
  const elapsed = useElapsed(converting);
  // 変換の進み具合を問い合わせるための番号（変換中だけ）
  const [jobId, setJobId] = useState<string | null>(null);
  const progress = useProgress(jobId);
  const estimateState = useEstimate(file);
  const [theme, setTheme] = useTheme();
  // チャット欄を開いているか。閉じているあいだは本文がページの幅いっぱいに広がる。選択はブラウザに保存する。
  const [chatOpen, setChatOpen] = useState(() => localStorage.getItem("chatOpen") === "1");
  const chatToggleRef = useRef<HTMLButtonElement>(null);
  // 本文の横に元のページの画像を並べるか。選択はブラウザに保存する。
  const [showPages, setShowPages] = useState(() => localStorage.getItem("showPages") !== "0");
  // 元のページの画像を大きくして本文と半分ずつ並べるか（画面の幅いっぱいまで広げる）
  const [largePages, setLargePages] = useState(() => localStorage.getItem("largePages") === "1");
  // 横のパネルに出す元のページ（本文で今読んでいるページ）
  const [currentPage, setCurrentPage] = useState(1);
  const textRef = useRef<HTMLDivElement>(null);
  // 手で直しているページ（区切りより前の部分は 0）。base は直し始めたときの版
  const [editing, setEditing] = useState<{ page: number; base: number; text: string; original: string } | null>(null);
  const [savingEdit, setSavingEdit] = useState(false);
  const editRef = useRef<HTMLTextAreaElement>(null);
  const editButtonRefs = useRef(new Map<number, HTMLButtonElement>());
  const focusEditButtonRef = useRef<number | null>(null);

  function changeLargePages(large: boolean) {
    setLargePages(large);
    localStorage.setItem("largePages", large ? "1" : "0");
  }

  /** ページの画像を別のウィンドウで開く。同じウィンドウを使い回すので、横に置いておけばページを替えて見比べられる */
  function openPageWindow(url: string) {
    const w = window.open(url, "yomiokoshi-page-image", "popup,width=900,height=1100");
    w?.focus();
  }
  // 読み方の形式（表示とダウンロードにだけ効く）。選択はブラウザに保存する。
  const [readingStyle, setReadingStyle] = useState<ReadingStyle>(() =>
    localStorage.getItem("readingStyle") === "symbols" ? "symbols" : "words",
  );
  const chatLogRef = useRef<HTMLOListElement>(null);
  const focusChatRef = useRef(false);

  const sending = pendingInstruction !== null;
  const pages = thumbnail.state === "loading" ? undefined : thumbnail.pages;
  const isDone = !!doc && !!file && docSource === file;
  const step = converting ? 1 : doc && (!file || isDone) ? 2 : file ? 1 : 0;
  const showDrop = (!converting && !isDone) || dragging;
  // 結果を開いているあいだは、ファイルを選ぶ欄を 1 行に小さくする（結果が主役。ドラッグ＆ドロップはそのまま受け付ける）
  const compactUpload = !!doc && !converting && (!file || isDone) && !dragging;

  const refreshHistory = useCallback(() => {
    listDocuments()
      .then(setHistory)
      .catch(() => setHistory((h) => h ?? []));
  }, []);

  useEffect(refreshHistory, [refreshHistory]);

  // ゆっくり変換の一覧を問い合わせる。待っているものがあるあいだは 10 秒ごと。
  // 一覧から消えたもの（終わって保存されたもの）があれば、「これまでの変換」を読み直して知らせる
  const jobsRef = useRef<Job[]>([]);
  const refreshJobs = useCallback(() => {
    listJobs()
      .then((next) => {
        const prev = jobsRef.current;
        jobsRef.current = next;
        setJobs(next);
        const finished = prev.filter((p) => p.status !== "error" && !next.some((n) => n.id === p.id));
        if (finished.length === 0) return;
        refreshHistory();
        // 終わったものの文書番号を聞いて、結果を開けるようにする
        Promise.all(finished.map((f) => getJob(f.id).catch(() => null))).then((done) => {
          const items = done
            .filter((j): j is Job => !!j && j.status === "done" && j.document_id !== null)
            .map((j) => ({ id: j.id, source_name: j.source_name, document_id: j.document_id as number }));
          if (items.length > 0) setFinishedJobs((f) => [...f.filter((x) => !items.some((i) => i.id === x.id)), ...items]);
        });
      })
      .catch(() => {});
  }, [refreshHistory]);

  // ゆっくり変換が終わったとき：画面で何もしていなければ、その結果を開く。
  // 別の結果を見ている・ファイルを選んでいる・変換中なら、勝手に切り替えず「結果を開く」ボタンを出して知らせる
  useEffect(() => {
    const next = finishedJobs.find((f) => !f.notified);
    if (!next) return;
    setFinishedJobs((list) => list.map((f) => (f.id === next.id ? { ...f, notified: true } : f)));
    if (!doc && !file && !converting) {
      setFinishedJobs((list) => list.filter((f) => f.id !== next.id));
      handleOpen(next.document_id, `${next.source_name} のゆっくり変換が終わったので、結果を開きました。`);
    } else {
      setAnnouncement(
        `${next.source_name} のゆっくり変換が終わりました。ページ上部のお知らせの「結果を表示」で開けます。`,
      );
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [finishedJobs]);

  useEffect(refreshJobs, [refreshJobs]);
  // 会社ごとの API キーが使えるか。開いたときに 1 回と、「再確認」を押したときに確かめる
  const [keys, setKeys] = useState<ProviderKey[] | "checking" | "failed">("checking");
  const checkKey = useCallback((announce = false) => {
    setKeys("checking");
    getKeyStatuses()
      .then((list) => {
        setKeys(list);
        if (announce) setAnnouncement(`API キー：${list.map((k) => `${k.label}は${KEY_LABELS[k.status]}`).join("、")}。`);
      })
      .catch(() => {
        setKeys("failed");
        if (announce) setAnnouncement("API キー：確認不可。");
      });
  }, []);
  useEffect(() => checkKey(), [checkKey]);
  // 設定で API キーを入れ直しているところ（どの会社か・入力中の文字・保存中か・断られた理由）
  const [keysEditable, setKeysEditable] = useState(false);
  const [keyEdit, setKeyEdit] = useState<{ provider: string; value: string; saving: boolean; error: string | null } | null>(
    null,
  );
  function closeKeyEdit(provider: string) {
    setKeyEdit(null);
    // 「変更」ボタンに戻す
    requestAnimationFrame(() => document.getElementById(`key-change-${provider}`)?.focus());
  }
  async function submitKey() {
    if (!keyEdit || keyEdit.saving || !keyEdit.value.trim()) return;
    const { provider: target, value } = keyEdit;
    setKeyEdit({ ...keyEdit, saving: true, error: null });
    try {
      const list = await saveKey(target, value);
      setKeys(list);
      const saved = list.find((k) => k.provider === target);
      setAnnouncement(
        `${saved?.label ?? ""}の API キーを保存しました（${saved?.hint ?? ""}、${KEY_LABELS[saved?.status ?? "unknown"]}）。`,
      );
      closeKeyEdit(target);
    } catch (err) {
      setKeyEdit({ provider: target, value, saving: false, error: errorMessage(err) || "保存できませんでした。" });
    }
  }
  // 変換に使う会社のキーに問題があれば、その状態（案内のカードを出す）
  /** そのモデルの会社の API キーの状態（確かめる前・確かめられなかったときは undefined） */
  function keyStatus(m: ModelInfo): KeyStatus | undefined {
    return Array.isArray(keys) ? keys.find((x) => x.provider === m.provider)?.status : undefined;
  }
  /** モデルを選べない理由。キーが未設定・無効なら選べない */
  function modelProblem(m: ModelInfo): string | null {
    const status = keyStatus(m);
    return status === "missing" || status === "invalid" ? `キー${KEY_LABELS[status]}` : null;
  }
  function pickModel(choice: string | null | undefined): ModelInfo | undefined {
    return models.find((m) => m.id === choice && !modelProblem(m)) ?? models.find((m) => !modelProblem(m)) ?? models[0];
  }
  const convertModel = pickModel(modelChoice);
  const provider: Provider = "api";
  // ゆっくり変換（Batch API）は、従量課金で、そのモデルが対応しているときだけ使える
  const batchAvailable = provider === "api" && convertModel?.batch !== false;
  const effectiveUrgency = batchAvailable ? urgency : "now";
  /** モデルの一覧で、緑のチェック（API キー有効）を出すか */
  function showKeyCheck(m: ModelInfo) {
    return keyStatus(m) === "ok";
  }
  /** モデルの id から画面に出す名前。null は既定のモデル。一覧にない（止めた）モデルは「AI」 */
  function modelLabel(id: string | null | undefined) {
    const m = id ? models.find((x) => x.id === id) : models[0];
    return m?.label ?? "AI";
  }
  // チャットも、歯車の設定で選んだモデルを使う
  const chatModel = convertModel;

  function openSettings(open: boolean) {
    setSettingsOpen(open);
    if (!open) settingsButtonRef.current?.focus();
  }
  // 開いたら、いま選んでいるモデルのラジオボタンへ。外をクリックしたら閉じる
  useEffect(() => {
    if (!settingsOpen) return;
    const panel = settingsPanelRef.current;
    (panel?.querySelector<HTMLElement>("input:checked") ?? panel?.querySelector<HTMLElement>("input, button"))?.focus();
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (!settingsPanelRef.current?.contains(t) && !settingsButtonRef.current?.contains(t)) setSettingsOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [settingsOpen]);
  /** 見積もりの金額（見た目用の短い形） */
  function estimateAmount(e: Estimate) {
    if (e.jpy_high <= 0) return "無料";
    if (effectiveUrgency === "batch") return jpyRange(e.jpy_low / 2, e.jpy_high / 2);
    return jpyRange(e.jpy_low, e.jpy_high);
  }
  /** 見積もりの金額のあとに添える、ほかの場合の金額 */
  function estimateSub(e: Estimate) {
    if (e.jpy_high <= 0) return "（無料枠）";
    if (!batchAvailable) return "";
    if (effectiveUrgency === "batch") return `（通常の場合 ${jpyRange(e.jpy_low, e.jpy_high)}）`;
    return `（ゆっくりの場合 ${jpyRange(e.jpy_low / 2, e.jpy_high / 2)}）`;
  }
  /** 見積もりを、選んでいるモデルの料金にする */
  const withModel = (e: Estimate): Estimate => ({ ...e, ...(convertModel ? e.by_model?.[convertModel.id] : undefined) });
  const inUseKey = Array.isArray(keys) ? keys.find((k) => k.in_use) : undefined;
  const keyProblem: Exclude<KeyStatus, "ok"> | null =
    keys === "failed" ? "unknown" : inUseKey && inUseKey.status !== "ok" ? inUseKey.status : null;
  const hideKeyCard = false;
  useEffect(() => {
    getConfig()
      .then((c) => {
        setModels(c.models);
        setKeysEditable(c.keys_editable);
      })
      .catch(() => setModels([]));
  }, []);
  const waitingJobs = jobs.some((j) => j.status !== "error");
  useEffect(() => {
    if (!waitingJobs) return;
    const id = setInterval(refreshJobs, 10_000);
    return () => clearInterval(id);
  }, [waitingJobs, refreshJobs]);

  async function handleCancelJob(job: Job) {
    try {
      await cancelJob(job.id);
      setAnnouncement(job.status === "error" ? `${job.source_name} の表示を消しました。` : `${job.source_name} のゆっくり変換を取り消しました。`);
    } catch (err) {
      setError({ where: "upload", title: "エラー：取り消し失敗", message: errorMessage(err) });
    }
    refreshJobs();
  }

  // 変換したときや、これまでの変換を開いたときは、結果の見出しに移動して続けて読めるようにする。
  useEffect(() => {
    if (doc && focusResultRef.current) {
      focusResultRef.current = false;
      resultHeadingRef.current?.focus();
    }
  }, [doc]);

  // 見積もりが出たら読み上げる（ファイルを選んだ直後。変換を始めていたら読まない）
  useEffect(() => {
    if (estimateState.state === "ready" && !converting)
      setAnnouncement(estimateText(withModel(estimateState.estimate), effectiveUrgency, provider, batchAvailable));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [estimateState]);

  // 工程が変わったら読み上げる（ページ数の更新は毎回読むとうるさいので読まない）
  const stageName = progress && progress.current >= 0 ? progress.stages[progress.current] : null;
  useEffect(() => {
    if (converting && stageName) setAnnouncement(`いまの工程：${stageName}`);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stageName]);

  // 手で直す欄：開いたら入力欄へ、閉じたらそのページの「修正」ボタンへフォーカスを移す
  const editingPage = editing?.page ?? null;
  useEffect(() => {
    if (editingPage !== null) {
      editRef.current?.focus();
    } else if (focusEditButtonRef.current !== null) {
      editButtonRefs.current.get(focusEditButtonRef.current)?.focus();
      focusEditButtonRef.current = null;
    }
  }, [editingPage]);

  // 別の文書を開いたら、直しかけの欄は閉じ、版の一覧も畳む
  useEffect(() => {
    setEditing(null);
    setAllVersions(false);
  }, [doc?.id]);

  function showDocument(next: DocumentDetail, focus: boolean) {
    focusResultRef.current = focus;
    setDoc(next);
    refreshHistory();
  }

  function chooseFile(f: File | null) {
    if (!f) return;
    const suffix = suffixOf(f.name);
    if (!SUFFIXES.includes(suffix)) {
      setError({
        where: "upload",
        title: "エラー：未対応の形式",
        message: `${f.name} は変換できない形式です。PDF、PowerPoint、Word、Excel、HTML、画像を選んでください。`,
        hint: UNSUPPORTED_HINTS[suffix],
      });
      return;
    }
    if (f.size > MAX_UPLOAD_BYTES) {
      setError({
        where: "upload",
        title: "エラー：ファイルサイズ超過",
        message: `${f.name} は ${formatSize(f.size)} です。${MAX_UPLOAD_MB}MB までのファイルを選んでください。`,
        hint: "PDF の場合は、ページを分けるか、画像の解像度を下げて保存し直すと小さくなります。",
      });
      return;
    }
    setError(null);
    setFile(f);
    setAnnouncement(`${f.name} を選びました。「変換する」ボタンで変換を始めます。`);
  }

  // ドロップ枠が隠れている（変換後）ときも、アップロード欄の上に落とせば選べるようにする
  function handleDragOver(e: DragEvent) {
    e.preventDefault();
    if (!converting) setDragging(true);
  }

  function handleDragLeave(e: DragEvent) {
    if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false);
  }

  function handleDrop(e: DragEvent) {
    e.preventDefault();
    setDragging(false);
    if (converting) return;
    const dropped = e.dataTransfer.files;
    chooseFile(dropped[0] ?? null);
    // ファイル欄の中身も落としたファイルに合わせる
    if (fileInputRef.current && dropped.length > 0) fileInputRef.current.files = dropped;
  }

  async function handleConvert() {
    if (!file || converting) return;
    const source = file;
    const id = newJobId();
    if (effectiveUrgency === "batch") {
      // ゆっくり変換：送ったら、このページでは待たない。終わると「これまでの変換」に入る
      setError(null);
      try {
        await startJob(source, id, convertModel?.id);
        setFile(null);
        if (fileInputRef.current) fileInputRef.current.value = "";
        setAnnouncement(
          `${source.name} をゆっくり変換で送りました。終わると結果を開きます。このページを閉じても続きます（そのときは「変換履歴」から開けます）。`,
        );
        refreshJobs();
        requestAnimationFrame(() => document.getElementById("jobs-heading")?.scrollIntoView({ block: "center" }));
      } catch (err) {
        const credit = isCreditExhausted(err);
        setError({
          where: "upload",
          title: credit ? CREDIT_TITLE : "エラー：送れませんでした",
          message: errorMessage(err),
          hint: credit ? CREDIT_HINT : "少し待ってから、もう一度「変換する」を押してください。",
        });
      }
      return;
    }
    setJobId(id);
    setConverting(true);
    setError(null);
    setAnnouncement(`${source.name} を変換しています。1 ページあたり数十秒かかります。`);
    try {
      const r = await convertFile(source, id, provider, convertModel?.id);
      setDocSource(source);
      showDocument(r.document, true);
      setAnnouncement(`変換が終わりました。料金は ${costLabel(r.cost)} でした。`);
    } catch (err) {
      const credit = isCreditExhausted(err);
      setError({
        where: "upload",
        title: credit ? CREDIT_TITLE : "エラー：変換失敗",
        message: errorMessage(err),
        hint: credit ? CREDIT_HINT : "少し待ってから、もう一度「変換する」を押してください。",
      });
      setAnnouncement("");
    } finally {
      setConverting(false);
      setJobId(null);
    }
  }

  async function handleOpen(id: number, message?: string) {
    setBusyId(id);
    setError(null);
    try {
      const d = await getDocument(id);
      setDocSource(null);
      setInstruction("");
      showDocument(d, true);
      setAnnouncement(message ?? `${d.source_name} を開きました。第${d.current_version}版を表示しています。`);
    } catch (err) {
      setError({ where: "history", title: "エラー：読み込み失敗", message: errorMessage(err) });
    } finally {
      setBusyId(null);
    }
  }

  /** 最初の状態に戻る（開いている結果を閉じる）。変換結果は「これまでの変換」に残っている */
  function startOver() {
    setDoc(null);
    setDocSource(null);
    setFile(null);
    setInstruction("");
    setError(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
    setAnnouncement("最初に戻りました。新しいファイルを選んでください。開いていた結果は「変換履歴」から開き直せます。");
    window.scrollTo({ top: 0 });
    requestAnimationFrame(() => document.getElementById("upload-heading")?.focus());
  }

  async function handleDelete(id: number) {
    const name = history?.find((d) => d.id === id)?.source_name ?? "変換結果";
    setBusyId(id);
    setError(null);
    try {
      await deleteDocument(id);
      if (doc?.id === id) {
        setDoc(null);
        setDocSource(null);
        setInstruction("");
      }
      setHistory((h) => h && h.filter((d) => d.id !== id));
      refreshHistory();
      setAnnouncement(`${name} を削除しました。`);
      document.getElementById("history-heading")?.focus();
      return true;
    } catch (err) {
      setError({ where: "history", title: "エラー：削除失敗", message: errorMessage(err) });
      return false;
    } finally {
      setBusyId(null);
    }
  }

  async function handleVersionChange(versionId: number) {
    if (!doc) return;
    setSwitchingVersion(true);
    setError(null);
    try {
      const d = await setCurrentVersion(doc.id, versionId);
      showDocument(d, false);
      setAnnouncement(`第${d.current_version}版を使います。表示とダウンロード、次の修正はこの版になります。`);
    } catch (err) {
      setError({ where: "result", title: "エラー：版の切り替え失敗", message: errorMessage(err) });
    } finally {
      setSwitchingVersion(false);
    }
  }

  async function handleChat(e?: FormEvent) {
    e?.preventDefault();
    const text = instruction.trim();
    if (!doc || !text || sending) return;
    setPendingInstruction(text);
    setError(null);
    setAnnouncement(`${chatModel?.label ?? "AI"} が考えています。`);
    setInstruction("");
    try {
      const r = await sendChat(doc.id, text, doc.current_version_id, provider, chatModel?.id);
      showDocument(r.document, false);
      setAnnouncement(
        r.changed ? `${r.reply} 第${r.document.current_version}版を作り、この版を使います。` : r.reply,
      );
    } catch (err) {
      const credit = isCreditExhausted(err);
      setError({
        where: "chat",
        title: credit ? CREDIT_TITLE : "エラー：送信失敗",
        message: errorMessage(err),
        hint: credit ? (
          <>
            {CREDIT_HINT}指示は入力欄に戻してあります。
          </>
        ) : (
          "指示は入力欄に戻しました。もう一度送信してください。"
        ),
      });
      setInstruction(text);
      setAnnouncement("");
    } finally {
      setPendingInstruction(null);
    }
  }

  /** ページの呼び名。「3枚目」「2ページ目」。区切りより前の部分は「はじめの部分」、区切りのない文書は「本文」 */
  function pageName(page: number, hasMarkers: boolean) {
    if (page === 0) return hasMarkers ? "はじめの部分" : "本文";
    return `${page}${doc?.page_unit ?? "ページ"}目`;
  }

  function startEdit(page: number) {
    if (!doc || savingEdit || editing?.page === page) return;
    // ほかのページを開いていても、変えていなければそのまま切り替える。
    // 変えていたら切り替えない（直しかけの文を失わないように）。保存するか、やめるかを先に選んでもらう
    if (editing && editing.text !== editing.original) {
      const name = pageName(editing.page, hasMarkers);
      setError({
        where: "edit",
        title: `${name}の修正が保存されていません`,
        message: `ほかのページを直す前に、${name}を「保存」するか「やめる」を押してください。`,
      });
      editRef.current?.focus();
      return;
    }
    if (error?.where === "edit") setError(null);
    const text = rawPageBody(doc.text, page);
    setEditing({ page, base: doc.current_version_id, text, original: text });
  }

  function closeEdit(page: number) {
    setEditing(null);
    focusEditButtonRef.current = page; // 閉じたら「修正」ボタンへ戻す（下の useEffect）
  }

  async function saveEdit(name: string) {
    if (!doc || !editing || savingEdit) return;
    setSavingEdit(true);
    setError(null);
    try {
      const next = await editPage(doc.id, editing.page, editing.text, editing.base);
      const changed = next.current_version !== doc.current_version;
      showDocument(next, false);
      closeEdit(editing.page);
      setAnnouncement(
        changed ? `${name}を直して、第${next.current_version}版を作りました。この版を使います。` : `${name}は変わっていません。`,
      );
    } catch (err) {
      setError({
        where: "edit",
        title: "エラー：保存失敗",
        message: errorMessage(err),
        hint: "直した文は入力欄に残してあります。もう一度保存してください。",
      });
    } finally {
      setSavingEdit(false);
    }
  }

  function handleEditKey(e: KeyboardEvent<HTMLTextAreaElement>, name: string) {
    if (e.key === "Escape") {
      e.preventDefault();
      if (editing) closeEdit(editing.page);
    } else if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      saveEdit(name);
    }
  }

  function toggleChat(open: boolean) {
    setChatOpen(open);
    localStorage.setItem("chatOpen", open ? "1" : "0");
    if (open) {
      focusChatRef.current = true; // 開いたら指示の入力欄へ（下の useEffect）
    } else {
      chatToggleRef.current?.focus();
    }
  }

  useEffect(() => {
    if (chatOpen && focusChatRef.current) {
      focusChatRef.current = false;
      instructionRef.current?.focus();
    }
  }, [chatOpen]);

  // やりとりが増えたら、チャット欄の中だけを最新の発言までスクロールする
  const messageCount = (doc?.messages.length ?? 0) + (pendingInstruction ? 1 : 0);
  useEffect(() => {
    const log = chatLogRef.current;
    if (log) log.scrollTop = log.scrollHeight;
  }, [messageCount, chatOpen]);

  // Ctrl+Enter（Mac は ⌘+Enter）で送信。Enter だけなら改行。
  function handleInstructionKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      handleChat();
    }
  }

  // 指示の例は入力欄に入れるだけで、送信はしない
  function applyExample(text: string) {
    setInstruction(text);
    instructionRef.current?.focus();
  }

  const canSend = !!instruction.trim() && !sending;
  const shownText = doc ? applyReadingStyle(doc.text, readingStyle) : "";
  const hasPageImages = !!doc && doc.page_images.length > 0;
  const segments = textSegments(shownText);
  const blocks = pageBlocks(segments);
  const hasMarkers = blocks.some((b) => b.marker !== null);
  const imagePages = doc ? [...doc.page_images].sort((a, b) => a - b) : [];
  // 横のパネル：元のページの画像があり「横に表示する」がオンなら、「元のページ」と「チャットで修正」のタブ。
  // ないときは、チャットを開いているあいだだけチャットを出す。
  const pagesTab = hasPageImages && showPages;
  const panelTab: "pages" | "chat" | null = pagesTab ? (chatOpen ? "chat" : "pages") : chatOpen ? "chat" : null;
  const wide = !!doc && pagesTab && largePages;

  // 開いた文書が変わったら、横のパネルは最初の画像のページから
  const firstImagePage = imagePages[0] ?? 1;
  useEffect(() => {
    setCurrentPage(firstImagePage);
  }, [doc?.id, firstImagePage]);

  // 本文で今読んでいるページ：画面の上から 3 分の 1 の位置を過ぎた区切りの行のうち、いちばん下のもの。
  // 画像は見える人のためのものなので、切り替わっても読み上げでは知らせない。
  useEffect(() => {
    if (!pagesTab || panelTab !== "pages") return;
    let frame = 0;
    const update = () => {
      frame = 0;
      const markers = textRef.current?.querySelectorAll<HTMLElement>("[data-page]");
      if (!markers || markers.length === 0) return;
      const line = window.innerHeight / 3;
      let page = Number(markers[0].dataset.page);
      for (const m of markers) {
        if (m.getBoundingClientRect().top <= line) page = Number(m.dataset.page);
        else break;
      }
      setCurrentPage(page);
    };
    const onScroll = () => {
      if (!frame) frame = requestAnimationFrame(update);
    };
    update();
    window.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("resize", onScroll);
    return () => {
      window.removeEventListener("scroll", onScroll);
      window.removeEventListener("resize", onScroll);
      if (frame) cancelAnimationFrame(frame);
    };
  }, [pagesTab, panelTab, shownText]);

  /** 急ぎ具合を変える。見積もりが出ていれば、新しい金額を読み上げる */
  function changeUrgency(next: "now" | "batch") {
    setUrgency(next);
    localStorage.setItem("urgency", next);
    if (estimateState.state === "ready")
      setAnnouncement(`${next === "batch" ? "ゆっくり" : "通常"}にしました。${estimateText(withModel(estimateState.estimate), next, provider, batchAvailable)}`);
  }


  /** 変換に使うモデルを変える。見積もりが出ていれば、新しい金額を読み上げる */
  function changeModel(id: string) {
    setModelChoice(id);
    localStorage.setItem("model", id);
    const e = estimateState.state === "ready" ? estimateState.estimate : null;
    const price = e?.by_model?.[id];
    const next = models.find((m) => m.id === id);
    const nextProvider: Provider = "api";
    const nextBatch = nextProvider === "api" && next?.batch !== false;
    const nextUrgency = nextBatch ? urgency : "now";
    setAnnouncement(
      `${modelLabel(id)}にしました。` +
        (e && price ? estimateText({ ...e, ...price }, nextUrgency, nextProvider, nextBatch) : ""),
    );
  }

  /** 横のパネルのタブを切り替える（チャットのタブを選んでいるかをブラウザに保存する） */
  function selectTab(tab: "pages" | "chat", focus = false) {
    const open = tab === "chat";
    setChatOpen(open);
    localStorage.setItem("chatOpen", open ? "1" : "0");
    if (focus) requestAnimationFrame(() => document.getElementById(`tab-${tab}`)?.focus());
  }

  function handleTabKey(e: KeyboardEvent<HTMLButtonElement>) {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
    e.preventDefault();
    const order: ("pages" | "chat")[] = ["pages", "chat"];
    const i = order.indexOf(panelTab ?? "pages");
    const next =
      e.key === "Home" ? order[0] : e.key === "End" ? order[1] : order[(i + (e.key === "ArrowRight" ? 1 : -1) + 2) % 2];
    selectTab(next, true);
  }

  /** そのページへ移る：画像を替え、本文もそのページの区切りの行までスクロールしてフォーカスを移す */
  function goToPage(n: number) {
    setCurrentPage(n);
    const marker = document.getElementById(`page-${n}`);
    if (marker) {
      marker.scrollIntoView({ block: "start" });
      marker.focus({ preventScroll: true });
    }
  }

  function changeReadingStyle(style: ReadingStyle) {
    setReadingStyle(style);
    localStorage.setItem("readingStyle", style);
    const label = READING_STYLES.find((r) => r.value === style)?.label ?? "";
    setAnnouncement(`読み方の形式を「${label}」にしました。表示とダウンロードに反映されます。`);
  }
  const fileMeta = file
    ? [
        FORMAT_NAMES[suffixOf(file.name)],
        formatSize(file.size),
        pages && `${pages}${pageUnit(file.name)}`,
        estimateState.state === "ready" && estimateChars(estimateState.estimate),
      ]
        .filter(Boolean)
        .join("・")
    : "";
  const latestVersion = doc ? Math.max(...doc.versions.map((v) => v.number)) : 0;
  // 版は新しい順。ふだんは最新の版と、使っている版（古いものを選んでいるとき）だけを出す
  const newestFirst = doc ? [...doc.versions].reverse() : [];
  const shownVersions = allVersions
    ? newestFirst
    : newestFirst.filter((v, i) => i === 0 || v.id === doc?.current_version_id);
  const hiddenVersionCount = newestFirst.length - shownVersions.length;
  const currentVersionInfo = doc?.versions.find((v) => v.id === doc.current_version_id);
  const versionHelp = doc
    ? (doc.versions.length < 2
        ? "チャットで直すと新しい版ができ、ここで使う版を選べるようになります。"
        : `全${doc.versions.length}版。表示・ダウンロード・次の修正は、選んだ版になります。古い版も消えずに残ります。`) +
      (currentVersionInfo ? `（第${currentVersionInfo.number}版は${formatDate(currentVersionInfo.created_at)}に作成）` : "")
    : "";
  const costNote = doc
    ? `変換 ${costLabel(doc.conversion_cost)}、チャット ${formatCost(doc.chat_usd, doc.chat_jpy)}。変換のモデルは ${modelLabel(doc.conversion_cost.model)}。円は 1 ドル ${doc.conversion_cost.usd_jpy_rate} 円で換算した目安です。`
    : "";
  const contentNote =
    doc && PAGED_SUFFIXES.includes(suffixOf(doc.source_name))
      ? `${doc.pages ? `${doc.pages}${doc.page_unit}・` : ""}「◯${doc.page_unit}目」の行が区切りです`
      : "";

  const waitingCount = jobs.filter((j) => j.status !== "error").length;
  const estimateReady = estimateState.state === "ready" ? withModel(estimateState.estimate) : null;
  const tabsShown = pagesTab; // タブは 2 つあるときだけ出す

  function focusJobsHeading() {
    const h = document.getElementById("jobs-heading");
    h?.scrollIntoView({ block: "start" });
    h?.focus({ preventScroll: true });
  }

  const chatPanel = doc && panelTab === "chat" && (
    <section
      id="chat-panel"
      aria-labelledby={tabsShown ? "tab-chat" : "chat-heading"}
      role={tabsShown ? "tabpanel" : undefined}
      className="chat-panel"
    >
      <div className="chat-head">
        {/* タブがあるときは、タブの文字と同じなので見た目では隠す（見出しで移動できるように残す） */}
        {/* 「変換結果」の中にあるので h3 */}
        <h3 id="chat-heading" className={tabsShown ? "visually-hidden" : undefined}>
          チャットで修正
        </h3>
        {!tabsShown && (
          <button type="button" className="button secondary small" onClick={() => toggleChat(false)}>
            チャットを閉じる
          </button>
        )}
      </div>
      <p className="muted small">
        指示すると、使う版（第{doc.current_version}版）をもとに新しい版を作ります。内容についての質問もできます。
      </p>

      <div className="examples" role="group" aria-label="指示の例">
        {EXAMPLES.map((ex) => (
          <button key={ex} type="button" className="chip" onClick={() => applyExample(ex)}>
            {ex}
          </button>
        ))}
      </div>

      {(doc.messages.length > 0 || pendingInstruction) && (
        // 欄の中だけがスクロールするので、キーボードでもスクロールできるようにフォーカスを受ける
        <ol className="chat-log" aria-label="やりとり" ref={chatLogRef} tabIndex={0}>
          {doc.messages.map((m) => (
            <li key={m.id} className={`chat-message ${m.role}`}>
              <span className="speaker">
                {m.role === "user" ? `あなた${m.base_version ? `（第${m.base_version}版に対して）` : ""}` : modelLabel(m.cost?.model)}
              </span>
              <span className="message-text">{m.content}</span>
              {m.created_version && (
                <span className="badge ok small">
                  <CheckIcon size={16} />第{m.created_version}版を作りました
                </span>
              )}
              {m.cost && <span className="message-cost">この回の料金：{costLabel(m.cost)}</span>}
            </li>
          ))}
          {pendingInstruction && (
            <li className="chat-message user">
              <span className="speaker">あなた（第{doc.current_version}版に対して）</span>
              <span className="message-text">{pendingInstruction}</span>
            </li>
          )}
        </ol>
      )}

      {error?.where === "chat" && <ErrorCard error={error} />}

      <form onSubmit={handleChat} className="chat-form">
        <label htmlFor="instruction">指示</label>
        <textarea
          ref={instructionRef}
          id="instruction"
          rows={4}
          aria-describedby="send-hint"
          placeholder="例：4枚目の表を、もっと短くまとめて"
          value={instruction}
          onChange={(e) => setInstruction(e.target.value)}
          onKeyDown={handleInstructionKey}
          disabled={sending}
        />
        <p className="model-note">
          モデル：{chatModel?.label ?? "AI"}
          <button type="button" className="link-button" onClick={() => openSettings(true)}>
            変更<span className="visually-hidden">（右上の設定を開く）</span>
          </button>
        </p>
        <div className="chat-form-foot">
          <p id="send-hint">Ctrl＋Enter（Mac は ⌘＋Enter）で送信。Enter は改行です。</p>
          <button type="submit" className="button primary send" disabled={!canSend}>
            {sending && <SpinnerIcon />}
            {sending ? "送信中…" : "送信"}
          </button>
        </div>
      </form>
    </section>
  );

  return (
    <div className={`page${wide ? " wide" : ""}`}>
      <header className="site-header">
        <div className="brand">
          <div className="brand-mark" aria-hidden="true">
            <SpeakerIcon />
          </div>
          <div className="brand-text">
            <h1>よみおこし</h1>
            <p>文書ファイルを、スクリーンリーダーで読みやすいテキストファイルに変換します。</p>
          </div>
        </div>
        <div className="header-tools">
          <div className="header-buttons">
          {/* 明るい表示と暗い表示の切り替え。押すたびに入れ替わる（読み上げでは「暗い表示、オン／オフ」） */}
          <button
            type="button"
            className="settings-button"
            aria-pressed={theme === "dark"}
            aria-label="暗い表示"
            title={theme === "dark" ? "明るい表示にする" : "暗い表示にする"}
            onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
          >
            {theme === "dark" ? <SunIcon /> : <MoonIcon />}
          </button>
          <div className="settings">
            <button
              type="button"
              ref={settingsButtonRef}
              className="settings-button"
              aria-expanded={settingsOpen}
              aria-controls={settingsOpen ? "settings-panel" : undefined}
              aria-label="設定"
              title="設定"
              onClick={() => openSettings(!settingsOpen)}
            >
              <GearIcon />
            </button>
            {settingsOpen && (
              <div
                id="settings-panel"
                ref={settingsPanelRef}
                className="settings-panel"
                role="group"
                aria-labelledby="settings-heading"
                onKeyDown={(e) => {
                  if (e.key === "Escape") {
                    e.preventDefault();
                    openSettings(false);
                  }
                }}
                // Tab で欄の外へ移ったら閉じる（開いたままだと、下の欄を隠してしまう）
                onBlur={(e) => {
                  const next = e.relatedTarget as Node | null;
                  if (next && !e.currentTarget.contains(next) && !settingsButtonRef.current?.contains(next)) {
                    setSettingsOpen(false);
                  }
                }}
              >
                <h2 id="settings-heading" className="settings-heading">
                  設定
                </h2>
                <fieldset className="settings-item" aria-describedby="model-use">
                  <legend>モデル</legend>
                  <p id="model-use" className="muted settings-note">
                    読み上げテキスト変換と修正で使用
                  </p>
                  <div className="radio-list">
                    {models.map((m) => {
                      const problem = modelProblem(m);
                      return (
                        <label key={m.id} className="radio-row">
                          <input
                            type="radio"
                            name="model"
                            value={m.id}
                            checked={convertModel?.id === m.id}
                            disabled={!!problem}
                            onChange={() => changeModel(m.id)}
                          />
                          {m.label}
                          {/* キーが使えるモデルには緑のチェック（マウスを重ねると「API キー有効」） */}
                          {showKeyCheck(m) && (
                            <span className="key-ok" title="API キー有効">
                              <CheckIcon />
                              <span className="visually-hidden">（API キー有効）</span>
                            </span>
                          )}
                          {problem && <span className="radio-note">（{problem}）</span>}
                        </label>
                      );
                    })}
                  </div>
                </fieldset>
                {/* 会社ごとの API キー。頭と下 4 桁だけを出し、自分が入れたキーか見分けられるようにする */}
                <fieldset className="settings-item">
                  <legend>API キー</legend>
                  {Array.isArray(keys) ? (
                    <div className="key-list">
                      {keys.map((k) =>
                        keyEdit?.provider === k.provider ? (
                          <div key={k.provider}>
                            <div className="key-row">
                              <label className="key-name" htmlFor={`key-input-${k.provider}`}>
                                {k.label}
                              </label>
                              <input
                                id={`key-input-${k.provider}`}
                                className="key-input"
                                type="password"
                                autoComplete="off"
                                spellCheck={false}
                                autoFocus
                                placeholder={`${KEY_PREFIXES[k.provider] ?? ""}…`}
                                value={keyEdit.value}
                                aria-describedby={keyEdit.error ? `key-error-${k.provider}` : undefined}
                                onChange={(e) => setKeyEdit({ ...keyEdit, value: e.target.value, error: null })}
                                onKeyDown={(e) => {
                                  if (e.key === "Enter") {
                                    e.preventDefault();
                                    void submitKey();
                                  } else if (e.key === "Escape") {
                                    // 設定の欄は閉じず、入力だけやめる
                                    e.preventDefault();
                                    e.stopPropagation();
                                    closeKeyEdit(k.provider);
                                  }
                                }}
                              />
                              <button
                                type="button"
                                className="button primary small"
                                disabled={keyEdit.saving || !keyEdit.value.trim()}
                                onClick={() => void submitKey()}
                              >
                                {keyEdit.saving ? "確認中…" : "保存"}
                              </button>
                              <button type="button" className="button secondary small" onClick={() => closeKeyEdit(k.provider)}>
                                やめる
                              </button>
                            </div>
                            {keyEdit.error && (
                              <p id={`key-error-${k.provider}`} role="alert" className="key-error">
                                {keyEdit.error}
                              </p>
                            )}
                          </div>
                        ) : (
                          <div key={k.provider} className="key-row">
                            <span className="key-name">{k.label}</span>
                            <span className="key-hint">{k.hint ?? "未設定"}</span>
                            {k.status === "ok" ? (
                              <span className="key-ok" title="API キー有効">
                                <CheckIcon />
                                <span className="visually-hidden">（有効）</span>
                              </span>
                            ) : (
                              k.hint && <span className="radio-note">（{KEY_LABELS[k.status]}）</span>
                            )}
                            {keysEditable && (
                              <button
                                id={`key-change-${k.provider}`}
                                type="button"
                                className="link-button"
                                onClick={() => setKeyEdit({ provider: k.provider, value: "", saving: false, error: null })}
                              >
                                {k.hint ? "変更" : "登録"}
                                <span className="visually-hidden">（{k.label}の API キー）</span>
                              </button>
                            )}
                          </div>
                        ),
                      )}
                    </div>
                  ) : (
                    <p className="settings-hint">{keys === "checking" ? "確認中…" : "確認不可"}</p>
                  )}
                  {!keysEditable && <p className="settings-hint">LAN に公開中のため、キーは .env で設定</p>}
                  <button type="button" className="link-button settings-recheck" onClick={() => checkKey(true)}>
                    API キーを再確認
                  </button>
                </fieldset>
                <button type="button" className="button secondary small" onClick={() => openSettings(false)}>
                  閉じる
                </button>
              </div>
            )}
          </div>
          </div>
        </div>
      </header>

      <div role="status" aria-live="polite" className="visually-hidden">
        {announcement}
      </div>

      {keyProblem && !hideKeyCard && (
        <div role="alert" className="error-card key-card">
          <WarningIcon />
          <div className="error-body">
            <p className="error-title">{KEY_PROBLEMS[keyProblem].title}</p>
            <p className="error-message">{KEY_PROBLEMS[keyProblem].message}</p>
            <p className="error-hint">{KEY_PROBLEMS[keyProblem].hint}</p>
            <button type="button" className="button secondary small" onClick={() => checkKey(true)}>
              再確認
            </button>
          </div>
        </div>
      )}

      <div className="steps-row">
        <ol className="steps" aria-label="手順">
          {STEPS.map((label, i) => {
            const state = i === step ? "current" : i < step ? "done" : "todo";
            return (
              <li key={label} className={`step ${state}`} aria-current={state === "current" ? "step" : undefined}>
                <span className="step-mark" aria-hidden="true">
                  {state === "done" ? "✓" : i + 1}
                </span>
                <span>{label}</span>
                {state === "done" && <span className="visually-hidden">（完了）</span>}
              </li>
            );
          })}
        </ol>
        {waitingCount > 0 && (
          <a
            href="#jobs-heading"
            className="jobs-pill"
            onClick={(e) => {
              e.preventDefault();
              focusJobsHeading();
            }}
          >
            <SpinnerIcon />
            ゆっくり変換：{waitingCount} 件待ち
          </a>
        )}
      </div>

      {/* ゆっくり変換が終わったことの目印（見える人向け。知らせは読み上げ領域で出す） */}
      {finishedJobs.length > 0 && (
        <div className="notice">
          <CheckIcon />
          <p className="notice-text">
            {finishedJobs.length === 1
              ? `${finishedJobs[0].source_name} のゆっくり変換が終わりました。`
              : `${finishedJobs.length} 件のゆっくり変換が終わりました。`}
          </p>
          <div className="notice-actions">
            {finishedJobs.length === 1 ? (
              <>
                <button
                  type="button"
                  className="button primary small"
                  onClick={() => {
                    const item = finishedJobs[0];
                    setFinishedJobs([]);
                    handleOpen(item.document_id);
                  }}
                >
                  結果を表示
                </button>
                <button
                  type="button"
                  className="button secondary small"
                  aria-label="お知らせを閉じる（結果は「変換履歴」に残ります）"
                  onClick={() => {
                    setFinishedJobs([]);
                    setAnnouncement("お知らせを閉じました。結果は「変換履歴」にあります。");
                  }}
                >
                  閉じる
                </button>
              </>
            ) : (
              <button type="button" className="button primary small" onClick={focusJobsHeading}>
                一覧を表示
              </button>
            )}
          </div>
        </div>
      )}

      <main className="main">
        <section
          aria-labelledby="upload-heading"
          className="card upload-card"
          onDragOver={handleDragOver}
          onDragLeave={handleDragLeave}
          onDrop={handleDrop}
        >
          <h2 id="upload-heading" tabIndex={-1}>
            ファイル選択
          </h2>

          {/* 本物のファイル選択欄。見た目は隠し、フォーカスしたときは見えているラベルに枠を出す（index.css）。 */}
          <input
            ref={fileInputRef}
            id="file-input"
            className="visually-hidden"
            type="file"
            accept={ACCEPT}
            aria-label="変換するファイルを選ぶ"
            aria-describedby="formats"
            onChange={(e) => chooseFile(e.target.files?.[0] ?? null)}
            disabled={converting}
          />

          {compactUpload ? (
            <div className="upload-compact">
              <label htmlFor="file-input" className="button secondary file-trigger">
                <FileIcon />
                別のファイルを選択
              </label>
              <p className="upload-compact-note" aria-hidden="true">
                または、この欄にドラッグ＆ドロップ
              </p>
              <p id="formats" className="visually-hidden">
                PDF、PowerPoint、Word、Excel、HTML、画像（PNG・JPEG）／{MAX_UPLOAD_MB}MB まで
              </p>
            </div>
          ) : showDrop ? (
            <div className={`dropzone${dragging ? " dragging" : ""}`}>
              <div className="dropzone-icon" aria-hidden="true">
                <UploadIcon />
              </div>
              <p className="dropzone-title" aria-hidden="true">
                {dragging ? "ここで離すと選べます" : "ここにファイルをドラッグ＆ドロップ"}
              </p>
              <p className="dropzone-or" aria-hidden="true">
                または
              </p>
              <label htmlFor="file-input" className="button primary file-trigger">
                <FileIcon />
                ファイルを選択
              </label>
              <p id="formats" className="formats">
                PDF、PowerPoint、Word、Excel、HTML、画像（PNG・JPEG）／{MAX_UPLOAD_MB}MB まで
              </p>
            </div>
          ) : (
            <p id="formats" className="visually-hidden">
              PDF、PowerPoint、Word、Excel、HTML、画像（PNG・JPEG）／{MAX_UPLOAD_MB}MB まで
            </p>
          )}

          {file && !compactUpload && (
            <div className="file-row">
              <div className="thumbnail" aria-hidden={thumbnail.state !== "ready"}>
                {thumbnail.state === "ready" && <img src={thumbnail.url} alt={`${file.name} の 1 ページ目`} />}
                {thumbnail.state === "loading" && <span className="thumbnail-loading">読み込み中…</span>}
                {thumbnail.state === "none" && (
                  <span className="thumbnail-format">{suffixOf(file.name).slice(1).toUpperCase()}</span>
                )}
              </div>
              <div className="file-meta">
                <p className="file-name">{file.name}</p>
                <p className="file-detail">{fileMeta}</p>
                {!isDone && estimateState.state === "loading" && (
                  <div className="progress-panel small-panel">
                    <ProgressView
                      title="費用の見積もり中"
                      progress={estimateState.progress}
                      elapsed={estimateState.elapsed}
                      note="文字の埋め込まれていないページは、何ページか選んで文字を読み取るので、十数秒かかることがあります。"
                    />
                  </div>
                )}
                {!isDone && estimateState.state === "error" && (
                  <div className="estimate">
                    <p className="estimate-main muted">費用を見積もれませんでした。変換はできます。</p>
                  </div>
                )}
                {!isDone && estimateReady && (
                  <div className="estimate">
                    {/* 見た目は 1 行に短く出し、読み上げでは 1 文で読む */}
                    <p className="estimate-main" aria-hidden="true">
                      見積もり{" "}
                      <strong className="estimate-amount">
                        {estimateAmount(estimateReady)}
                      </strong>{" "}
                      <span className="estimate-sub">
                        {estimateSub(estimateReady)}
                      </span>
                    </p>
                    <p className="visually-hidden">{estimateText(estimateReady, effectiveUrgency, provider, batchAvailable)}</p>
                  </div>
                )}
                <div className="file-actions">
                  {converting ? (
                    <button type="button" className="button primary" disabled>
                      <SpinnerIcon />
                      変換中…
                    </button>
                  ) : isDone ? (
                    <>
                      <p className="badge ok">
                        <CheckIcon />
                        変換済み
                      </p>
                      <label htmlFor="file-input" className="button secondary small file-trigger">
                        別のファイルを変換
                      </label>
                    </>
                  ) : (
                    <>
                      {/* 支払い方と急ぎ具合は、1 行の小さな切り替えにする。ゆっくり変換が使えないときは、急ぎ具合は出さない */}
                      <div className="choices">
                        <p className="seg model-note">
                          モデル：{convertModel?.label ?? "AI"}
                          <button type="button" className="link-button" onClick={() => openSettings(true)}>
                            変更<span className="visually-hidden">（右上の設定を開く）</span>
                          </button>
                        </p>
                        {batchAvailable && (
                          <fieldset className="seg">
                            <legend>変換の速さ</legend>
                            <div className="seg-options">
                              <label className="seg-option">
                                <input
                                  type="radio"
                                  name="urgency"
                                  checked={effectiveUrgency === "now"}
                                  onChange={() => changeUrgency("now")}
                                />
                                通常
                              </label>
                              <label className="seg-option">
                                <input
                                  type="radio"
                                  name="urgency"
                                  checked={effectiveUrgency === "batch"}
                                  onChange={() => changeUrgency("batch")}
                                />
                                ゆっくり（半額）
                              </label>
                            </div>
                          </fieldset>
                        )}
                      </div>
                      <button type="button" className="button primary" onClick={handleConvert}>
                        <ArrowIcon />
                        {effectiveUrgency === "batch" ? "ゆっくり変換で送信" : "変換開始"}
                      </button>
                      <label htmlFor="file-input" className="button secondary">
                        別のファイルを選択
                      </label>
                    </>
                  )}
                </div>
              </div>
            </div>
          )}

          {converting && file && (
            <div className="progress-panel">
              <ProgressView
                title="変換中"
                progress={progress}
                elapsed={elapsed}
                estimate={estimate(pages, pageUnit(file.name))}
                waitingText="準備しています…"
                note="終わったら、結果の見出しに移動して読み上げでお知らせします。工程が変わったときも読み上げます。このページは閉じずにお待ちください。"
              />
            </div>
          )}
        </section>

        {error?.where === "upload" && <ErrorCard error={error} />}

        {doc && (
          <section aria-labelledby="result-heading" className="card result-card">
            <div className="result-title">
              <h2 id="result-heading" ref={resultHeadingRef} tabIndex={-1}>
                変換結果
              </h2>
              <button
                type="button"
                className="button secondary small start-over"
                aria-describedby="start-over-desc"
                onClick={startOver}
                disabled={converting || sending}
              >
                <ArrowIcon />
                最初に戻る
              </button>
              <span id="start-over-desc" className="visually-hidden">
                新しいファイルを変換します。この結果は「変換履歴」に残ります。
              </span>
            </div>
            <p className="result-source">
              {doc.source_name}・{formatDate(doc.created_at)}に変換
            </p>

            {/* この文書について：料金・変換時間・版・ダウンロード */}
            <div className="doc-box">
              <dl className="doc-meta">
                <div className="meta-item">
                  <dt>料金（合計）</dt>
                  <dd>
                      <>
                        <strong className="cost-big">約 {formatJpy(doc.total_jpy)} 円</strong>
                        <span className="cost-usd">（{doc.total_usd.toFixed(4)} ドル）</span>
                      </>
                  </dd>
                </div>
                <div className="meta-item">
                  <dt>モデル</dt>
                  <dd>{modelLabel(doc.conversion_cost.model)}</dd>
                </div>
                {doc.conversion_seconds !== null && (
                  <div className="meta-item">
                    <dt>変換時間</dt>
                    <dd>
                      {formatDuration(doc.conversion_seconds)}
                      {runNote(doc.conversion_cost)}
                    </dd>
                  </div>
                )}
                {currentVersionInfo && (
                  <div className="meta-item">
                    <dt>文字数</dt>
                    <dd>{charsLabel(currentVersionInfo.chars)}</dd>
                  </div>
                )}
                {doc.versions.length < 2 && (
                  <div className="meta-item">
                    <dt>版</dt>
                    <dd>第1版（変換したもの）</dd>
                  </div>
                )}
              </dl>
              {doc.versions.length >= 2 && (
                <fieldset className="version-picker">
                  <legend>使用する版</legend>
                  {/* 切り替え中も無効にはしない（フォーカスが外れないように）。そのあいだの変更は受けない */}
                  <div className="radio-list version-list">
                    {shownVersions.map((v) => (
                      <label key={v.id} className="radio-row">
                        <input
                          type="radio"
                          name="version"
                          value={v.id}
                          checked={doc.current_version_id === v.id}
                          onChange={() => {
                            if (!switchingVersion && !sending) handleVersionChange(v.id);
                          }}
                        />
                        {describeVersion(v, latestVersion)}
                      </label>
                    ))}
                  </div>
                  {(hiddenVersionCount > 0 || allVersions) && (
                    <button
                      type="button"
                      className="link-button version-more"
                      aria-expanded={allVersions}
                      onClick={() => setAllVersions(!allVersions)}
                    >
                      {allVersions ? "最新の版だけにする" : `ほかの版も表示（あと${hiddenVersionCount}版）`}
                    </button>
                  )}
                </fieldset>
              )}
              {/* 「内訳」「版について」は同じ行に固定し、開いた説明はその下に出す（開いても押す場所が動かない） */}
              <div className="disclosures">
                <div className="disclosure-row">
                  <button
                    type="button"
                    className="disclosure-toggle"
                    aria-expanded={infoOpen.cost}
                    aria-controls="info-cost"
                    onClick={() => setInfoOpen((o) => ({ ...o, cost: !o.cost }))}
                  >
                    内訳
                  </button>
                  <button
                    type="button"
                    className="disclosure-toggle"
                    aria-expanded={infoOpen.version}
                    aria-controls="info-version"
                    onClick={() => setInfoOpen((o) => ({ ...o, version: !o.version }))}
                  >
                    版について
                  </button>
                </div>
                <p id="info-cost" className="disclosure-panel" hidden={!infoOpen.cost}>
                  {costNote}
                </p>
                <p id="info-version" className="disclosure-panel" hidden={!infoOpen.version}>
                  {versionHelp}
                </p>
              </div>

              <div className="doc-actions">
                <div className="result-actions">
                  <button
                    type="button"
                    className="button primary"
                    onClick={() => downloadText(downloadName(doc), shownText)}
                  >
                    <DownloadIcon />
                    読み上げテキスト
                    <span className="visually-hidden">をダウンロード（{downloadName(doc)}）</span>
                  </button>
                  {doc.has_original && (
                    // 元の入力ファイル（見比べたり、別の方法で読んだりするため）
                    <a
                      className="button secondary button-link"
                      href={originalUrl(doc.id, doc.created_at)}
                      download={doc.source_name}
                    >
                      <DownloadIcon />
                      元のファイル
                      <span className="visually-hidden">をダウンロード（{doc.source_name}）</span>
                    </a>
                  )}
                  {!pagesTab && (
                    <button
                      type="button"
                      ref={chatToggleRef}
                      className={`button secondary chat-toggle${chatOpen ? " active" : ""}`}
                      aria-expanded={chatOpen}
                      aria-controls="chat-panel"
                      onClick={() => toggleChat(!chatOpen)}
                    >
                      <ChatIcon />
                      チャットで修正
                    </button>
                  )}
                </div>
                {/* ダウンロードされるファイル名（読み上げではボタンの名前に入れてある） */}
                <p className="download-names" aria-hidden="true">
                  {truncateMiddle(downloadName(doc), 28)}
                  {doc.has_original && <>　元：{truncateMiddle(doc.source_name, 28)}</>}
                </p>
              </div>
            </div>

            {error?.where === "result" && <ErrorCard error={error} />}

            <fieldset className="view-settings">
              <legend>表示設定</legend>
              <div className="setting-item">
                <label className="check">
                  <input
                    type="checkbox"
                    checked={readingStyle === "symbols"}
                    onChange={(e) => changeReadingStyle(e.target.checked ? "symbols" : "words")}
                  />
                  図の説明とページの区切りを記号で囲む
                </label>
                <details className="disclosure">
                  <summary>説明</summary>
                  <p>{SYMBOLS_HINT}</p>
                </details>
              </div>
              {hasPageImages && (
                <label className="check">
                  <input
                    type="checkbox"
                    checked={showPages}
                    onChange={(e) => {
                      setShowPages(e.target.checked);
                      localStorage.setItem("showPages", e.target.checked ? "1" : "0");
                    }}
                  />
                  元のページを横に表示
                </label>
              )}
              {pagesTab && (
                <fieldset className="page-size">
                  <legend>画像サイズ</legend>
                  <label>
                    <input type="radio" name="page-size" checked={!largePages} onChange={() => changeLargePages(false)} />
                    標準
                  </label>
                  <label>
                    <input type="radio" name="page-size" checked={largePages} onChange={() => changeLargePages(true)} />
                    大
                  </label>
                </fieldset>
              )}
            </fieldset>

            <div className="content-head">
              <h3>内容（第{doc.current_version}版）</h3>
              {contentNote && <p>{contentNote}</p>}
            </div>

            <div className={`reading${panelTab ? " with-panel" : ""}${wide ? " large" : ""}`}>
              {/* 本文は 1 つの pre-wrap。区切りの行にだけ目印を付ける（前後のページへ移るボタンの行き先） */}
              <div className="result-text" ref={textRef}>
                {blocks.map((b) => {
                  const name = pageName(b.page, hasMarkers);
                  const isEditing = editing?.page === b.page;
                  return (
                    <div key={b.page} className="page-block">
                      {b.marker !== null && (
                        <span id={`page-${b.page}`} data-page={b.page} tabIndex={-1} className="page-marker">
                          {b.marker}
                        </span>
                      )}
                      {isEditing && editing ? (
                        <div className="page-editor">
                          {/* 見出しは読み上げ用だけ。目で見る人には入力欄が開いたことで分かる */}
                          <label htmlFor="page-edit" className="visually-hidden">
                            {name}を手で修正
                          </label>
                          <p id="page-edit-hint" className="page-editor-hint">
                            Esc で編集をキャンセル
                          </p>
                          <textarea
                            id="page-edit"
                            ref={editRef}
                            className="page-editor-input"
                            aria-describedby="page-edit-hint"
                            value={editing.text}
                            rows={Math.min(30, Math.max(6, editing.text.split("\n").length + 2))}
                            onChange={(e) => setEditing({ ...editing, text: e.target.value })}
                            onKeyDown={(e) => handleEditKey(e, name)}
                          />
                          {error?.where === "edit" && <ErrorCard error={error} />}
                          <div className="page-editor-actions">
                            <button
                              type="button"
                              className="button primary small"
                              disabled={savingEdit}
                              onClick={() => saveEdit(name)}
                            >
                              {savingEdit ? "保存中…" : "保存"}
                            </button>
                            <button
                              type="button"
                              className="button secondary small"
                              disabled={savingEdit}
                              onClick={() => {
                                if (error?.where === "edit") setError(null);
                                closeEdit(b.page);
                              }}
                            >
                              やめる
                            </button>
                          </div>
                        </div>
                      ) : (
                        <>
                          {/* 枠をクリックしても直せる（文字を選んでいるときは開かない）。キーボードでは下のボタンで */}
                          <span
                            className="text-chunk editable"
                            onClick={() => {
                              if (!window.getSelection()?.isCollapsed) return;
                              startEdit(b.page);
                            }}
                          >
                            {b.text}
                          </span>
                          <button
                            type="button"
                            className="page-edit-button"
                            ref={(el) => {
                              if (el) editButtonRefs.current.set(b.page, el);
                              else editButtonRefs.current.delete(b.page);
                            }}
                            onClick={() => startEdit(b.page)}
                          >
                            {name}を修正
                          </button>
                        </>
                      )}
                    </div>
                  );
                })}
              </div>

              {panelTab && (
                <div className="side-panel">
                  {tabsShown && (
                    <div className="tabs" role="tablist" aria-label="本文の横に出すもの">
                      {(
                        [
                          ["pages", "元のページ"],
                          ["chat", "チャットで修正"],
                        ] as const
                      ).map(([key, label]) => (
                        <button
                          key={key}
                          id={`tab-${key}`}
                          type="button"
                          role="tab"
                          className="tab"
                          aria-selected={panelTab === key}
                          aria-controls={key === "pages" ? "panel-pages" : "chat-panel"}
                          tabIndex={panelTab === key ? 0 : -1}
                          onClick={() => selectTab(key)}
                          onKeyDown={handleTabKey}
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                  )}
                  {panelTab === "pages" && (
                    <div id="panel-pages" role="tabpanel" aria-labelledby="tab-pages">
                      <PagePanel
                        docId={doc.id}
                        createdAt={doc.created_at}
                        pages={imagePages}
                        current={currentPage}
                        unit={doc.page_unit}
                        total={doc.pages}
                        large={largePages}
                        onToggleLarge={() => changeLargePages(!largePages)}
                        onGo={goToPage}
                        onOpenWindow={openPageWindow}
                      />
                    </div>
                  )}
                  {chatPanel}
                </div>
              )}
            </div>
          </section>
        )}

        <JobsList
          jobs={jobs}
          finished={finishedJobs}
          onCancel={handleCancelJob}
          modelLabel={modelLabel}
          onOpen={(item) => {
            setFinishedJobs((list) => list.filter((f) => f.id !== item.id));
            handleOpen(item.document_id);
          }}
          onDismiss={(item) => {
            setFinishedJobs((list) => list.filter((f) => f.id !== item.id));
            setAnnouncement(`${item.source_name} の表示を消しました。結果は「変換履歴」にあります。`);
          }}
        />

        {error?.where === "history" && <ErrorCard error={error} />}
        <HistoryList
          documents={history}
          openId={doc?.id ?? null}
          busyId={busyId}
          onOpen={handleOpen}
          onDelete={handleDelete}
        />
      </main>

      <footer className="site-footer">
        <p>
          {/* 作業中の画面を残したまま読めるよう、新しいタブで開く（読み上げでもそう伝える） */}
          <a href="/method.html" target="_blank" rel="noopener noreferrer">
            読み上げテキストの生成手法<span className="visually-hidden">（新しいタブで開きます）</span>
          </a>
        </p>
      </footer>
    </div>
  );
}
