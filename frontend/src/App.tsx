import React, { useCallback, useEffect, useRef, useState, type DragEvent, type FormEvent, type KeyboardEvent } from "react";
import {
  startConvert,
  deleteDocument,
  editPage,
  ApiError,
  getConfig,
  getKeyStatuses,
  saveKey,
  getDocument,
  isCreditExhausted,
  cancelJob,
  resumeJob,
  finishJob,
  listDocuments,
  listJobs,
  getJob,
  startJob,
  newJobId,
  originalUrl,
  sendChat,
  estimateChat,
  setCurrentVersion,
  setSourceLang,
  nameLanguage,
  estimateTranslation,
  startTranslate,
  startSpeech,
  estimateSpeech,
  audioUrl,
  type SpeechEstimate,
  type DocumentDetail,
  type TranslateEstimate,
  type ChatEstimate,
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
  formsOf,
  kindOfUnit,
  LANG_ORDER,
  LANGS,
  registerLanguage,
  SOURCE_LANGS,
  sourceLangInfo,
  pageBlocks,
  pageUnit,
  rawPageBody,
  suffixOf,
  textSegments,
  truncate,
  truncateMiddle,
  type Lang,
  type ReadingStyle,
} from "./format";
import { PAGED_SUFFIXES, useElapsed, useEstimate, useProgress, useTheme, useThumbnail } from "./hooks";
import HistoryList from "./HistoryList";
import JobsList, { type FinishedJob } from "./JobsList";
import PagePanel from "./PagePanel";
import ProgressView from "./ProgressView";
import CostTable, { costsByLanguage, versionModel, yen } from "./CostTable";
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
  where: "upload" | "result" | "chat" | "history" | "edit" | "translate" | "speech";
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

/** 1 件あたりの上限額（円）の選択肢。見積もりの高い方がこれを超えたら、実行の前に確かめる */
const CONFIRM_LIMITS = [10, 50, 100, 500];
const DEFAULT_CONFIRM_LIMIT = 50;

/** 実行の前の確認。where は、どのボタンの下に出すか */
type Confirm = {
  where: "convert" | "translate" | "chat" | "rest" | "speech";
  message: string;
  note?: string;
  okLabel: string;
  onOk: () => void;
};

/** 実行の前の確認の欄。出たらフォーカスを移して読み上げる。Esc で「やめる」 */
function ConfirmBox({ confirm, onCancel }: { confirm: Confirm; onCancel: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    ref.current?.focus();
  }, [confirm]);
  return (
    <div
      ref={ref}
      className="confirm-box"
      role="group"
      aria-labelledby="confirm-message"
      aria-describedby={confirm.note ? "confirm-note" : undefined}
      tabIndex={-1}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          onCancel();
        }
      }}
    >
      <p id="confirm-message" className="confirm-message">
        {confirm.message}
      </p>
      {confirm.note && (
        <p id="confirm-note" className="confirm-note">
          {confirm.note}
        </p>
      )}
      <div className="confirm-actions">
        <button type="button" className="button primary small" onClick={confirm.onOk}>
          {confirm.okLabel}
        </button>
        <button type="button" className="button secondary small" onClick={onCancel}>
          やめる
        </button>
      </div>
    </div>
  );
}

/** 偽の LLM（開発用）だけを選べるようにするか。アドレスに ?fake=1 を付けて開くとそうなる
 * （このタブのあいだ覚える。?fake=0 で戻す） */
function fakeFlag() {
  const flag = new URLSearchParams(window.location.search).get("fake");
  if (flag === "1") sessionStorage.setItem("fake", "1");
  if (flag === "0") sessionStorage.removeItem("fake");
  return sessionStorage.getItem("fake") === "1";
}

/** 承知した額に達して止まっている変換の欄。出たらフォーカスを移して読み上げる */
function PauseBox({
  job,
  onChoose,
  showName = false,
}: {
  job: Job;
  onChoose: (choice: "continue" | "finish") => void;
  /** 何の変換かを書き添える（その言語を表示していないときの翻訳など） */
  showName?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    ref.current?.focus();
  }, [job.id]);
  const unit = job.translate_lang || job.kind === "speech" ? "区切り" : job.progress?.unit || "ページ";
  const verb = job.kind === "speech" ? "音声ファイルの作成" : job.translate_lang ? "翻訳" : "変換";
  const left = (job.total ?? 0) - job.done;
  const choose = (c: "continue" | "finish") => {
    setBusy(true);
    onChoose(c);
  };
  return (
    <div ref={ref} className="confirm-box" role="group" aria-labelledby="pause-message" aria-describedby="pause-note" tabIndex={-1}>
      <p id="pause-message" className="confirm-message">
        {showName && `${job.source_name}：`}
        承知した額{job.limit_jpy !== null ? `（約 ${formatJpy(job.limit_jpy)} 円）` : ""}を超えそうなので、{verb}を止めています。
        {job.done} / {job.total} {unit}終わり、ここまで {job.spent ? costLabel(job.spent) : "約 0 円"}です。
      </p>
      <p id="pause-note" className="confirm-note">
        残りの {left} {unit}は
        {job.remaining_jpy !== null ? `、さらに 約 ${formatJpy(job.remaining_jpy)} 円かかる見込みです。` : "、料金の見込みがまだ分かりません。"}
        「ここまでで終える」と、終わった{unit}までを保存します。
        同時に頼んでいた{unit}も最後まで終えるので、使った額は承知した額を超えることがあります。
      </p>
      <div className="confirm-actions">
        <button type="button" className="button primary small" disabled={busy} onClick={() => choose("continue")}>
          続ける
        </button>
        <button type="button" className="button secondary small" disabled={busy} onClick={() => choose("finish")}>
          ここまでで終える
        </button>
      </div>
    </div>
  );
}

/** ダウンロードのボタンの文字。2 行目に小さく「ダウンロード」と出す（読み上げでは、ボタンの名前の「〜をダウンロード」で伝える） */
function DownloadLabel({ children }: { children: React.ReactNode }) {
  return (
    <span className="download-label">
      <span>{children}</span>
      <span className="download-sub" aria-hidden="true">
        ダウンロード
      </span>
    </span>
  );
}

/** 音声の長さ（「約 12 分」「約 1 時間 20 分」） */
function durationLabel(seconds: number) {
  const minutes = Math.round(seconds / 60);
  if (minutes < 1) return "1 分未満";
  if (minutes < 60) return `約 ${minutes} 分`;
  return `約 ${Math.floor(minutes / 60)} 時間${minutes % 60 ? ` ${minutes % 60} 分` : ""}`;
}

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
  if (v.origin === "rest")
    return `${head}：残りの${v.instruction ?? ""}を${v.lang ? "翻訳" : "変換"}（第${v.parent_number}版から）${chars}`;
  if (v.origin === "translate") return `${head}：原文の第${v.parent_number}版から作成${chars}`;
  if (v.origin === "edit") return `${head}：${v.instruction ?? ""}を手で修正（第${v.parent_number}版から）${chars}`;
  return `${head}：「${truncate(v.instruction ?? "", 30)}」で修正（第${v.parent_number}版から）${chars}`;
}

/** ダウンロードのファイル名。翻訳は言語の印（_en など）、第 2 版以降は版の番号を付ける */
function downloadName(doc: DocumentDetail, lang: Lang, number: number) {
  const tag = LANGS[lang].fileTag + (number === 1 ? "" : `_第${number}版`);
  return doc.filename.replace(/\.txt$/, `${tag}.txt`);
}

/** その言語の「使う版」の番号（翻訳がまだなければ null） */
function currentNumber(d: DocumentDetail, lang: Lang) {
  if (lang === "") return d.current_version;
  return d.translations.find((t) => t.lang === lang)?.current_version ?? null;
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
// API キーの頭の文字。先頭のものを入力欄の見本に出す。合わないときは注意を出すだけで、保存はできる
const KEY_PREFIXES: Record<string, string[]> = { anthropic: ["sk-ant-"], openai: ["sk-"], gemini: ["AQ.", "AIza"] };
/** 入力中のキーの頭の文字が、いつもの形と違うか（打ち始めは見ない） */
function unusualKey(provider: string, value: string): boolean {
  const key = value.trim();
  const prefixes = KEY_PREFIXES[provider] ?? [];
  return key.length >= 8 && prefixes.length > 0 && !prefixes.some((p) => key.startsWith(p));
}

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
  // 選んだモデル。偽の LLM を使うときは、ふだんの選択とは別に覚える
  const [modelChoice, setModelChoice] = useState(() => localStorage.getItem(fakeFlag() ? "fakeModel" : "model") ?? "");
  // 登録されているすべてのモデルの名前（選択肢に出さない軽いモデルなども。料金の内訳に出す）
  const [modelLabels, setModelLabels] = useState<Record<string, string>>({});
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
  // このタブで始めた変換の仕事（一覧の「終わりました」のお知らせには出さない。終わったら、ここで結果を開く）
  const ownJobsRef = useRef(new Set<string>());
  const [cancelingJob, setCancelingJob] = useState(false);
  // 承知した額に達して止まっている、このタブの変換（変換中の欄・残りのページの欄に出す）と、選んだ答えを返す先
  const [pausedJob, setPausedJob] = useState<Job | null>(null);
  const pauseChoiceRef = useRef<((choice: "continue" | "finish") => void) | null>(null);
  // このタブで、残りのページを変換している仕事
  const [restJobId, setRestJobId] = useState<string | null>(null);
  const [cancelingRest, setCancelingRest] = useState(false);
  const progress = useProgress(jobId);
  const restProgress = useProgress(restJobId);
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
  // 表示している言語（原文は ""）。別の文書を開いたら原文に戻す
  const [viewLang, setViewLang] = useState<Lang>("");
  const viewTranslation = doc && viewLang ? doc.translations.find((t) => t.lang === viewLang) : undefined;
  // 表示している言語の「使う版」。翻訳をまだ作っていない言語では null
  const view = !doc
    ? null
    : viewLang === ""
      ? { versionId: doc.current_version_id, number: doc.current_version, text: doc.text }
      : viewTranslation
        ? { versionId: viewTranslation.current_version_id, number: viewTranslation.current_version, text: viewTranslation.text }
        : null;
  const viewVersions = doc ? doc.versions.filter((v) => v.lang === viewLang) : [];
  // 名前で指定した言語（タイ語など）の形を LANGS に足しておく（もうあれば何もしない）
  doc?.languages.forEach(registerLanguage);
  const langForms = LANGS[viewLang] ?? LANGS[""];
  // 本文の区切りの行と図の説明の形。原文は、原文の言語によって形が違うので本文から見分ける
  const textLang: Lang = viewLang !== "" ? viewLang : formsOf(view?.text ?? "");
  const textForms = LANGS[textLang];
  // 本文の lang 属性。原文は判定した言語
  const htmlLang = viewLang !== "" ? langForms.htmlLang : sourceLangInfo(doc?.source_lang ?? "ja").htmlLang;
  // 原文の言語を直す欄を開いているか
  const [sourceLangOpen, setSourceLangOpen] = useState(false);
  // 「ほかの言語」：名前を入れる欄を開いているか・入れた名前・確かめた結果
  const [otherLangOpen, setOtherLangOpen] = useState(false);
  const [otherLangName, setOtherLangName] = useState("");
  const [otherLangBusy, setOtherLangBusy] = useState(false);
  const [otherLangResult, setOtherLangResult] = useState<
    { kind: "unknown" | "same"; name: string } | { kind: "ambiguous"; name: string; candidates: string[] } | null
  >(null);
  // 名前で確かめて、まだ翻訳を作っていない言語（選択肢に出す）
  const [namedLangs, setNamedLangs] = useState<string[]>([]);
  // 翻訳中の言語と、進み具合を問い合わせる番号
  const [translateJob, setTranslateJob] = useState<{ jobId: string; lang: Lang } | null>(null);
  const translateProgress = useProgress(translateJob?.jobId ?? null);
  const [cancelingTranslate, setCancelingTranslate] = useState(false);
  const translateElapsed = useElapsed(translateJob !== null);
  // 翻訳の見積もり（表示している言語と、原文の使う版に対するもの）
  const [translateEstimate, setTranslateEstimate] = useState<
    { lang: Lang; versionId: number; estimate: TranslateEstimate } | null
  >(null);
  // 音声ファイル：使うモデル（設定から）、作っている版と仕事、見積もり（表示している版に対するもの）
  const [speechModel, setSpeechModel] = useState<ModelInfo | null>(null);
  const [speechJob, setSpeechJob] = useState<{ jobId: string; docId: number; versionId: number } | null>(null);
  const speechProgress = useProgress(speechJob?.jobId ?? null);
  const [cancelingSpeech, setCancelingSpeech] = useState(false);
  const speechElapsed = useElapsed(speechJob !== null);
  const [speechEstimate, setSpeechEstimate] = useState<{ versionId: number; estimate: SpeechEstimate } | null>(null);
  const contentHeadingRef = useRef<HTMLHeadingElement>(null);
  const focusContentRef = useRef(false);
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

  // 開いている文書に翻訳や音声ファイルが増えたら、変換履歴の印も読み直す
  const docMarks = doc
    ? `${doc.id}:${new Set(doc.versions.filter((v) => v.lang).map((v) => v.lang)).size}:${doc.audio.some((a) => a.seconds != null)}`
    : "";
  const docMarksRef = useRef(docMarks);
  useEffect(() => {
    const before = docMarksRef.current;
    docMarksRef.current = docMarks;
    // 同じ文書で、印が変わったときだけ（開いただけなら読み直さない）
    if (before && docMarks && before.split(":")[0] === docMarks.split(":")[0] && before !== docMarks) refreshHistory();
  }, [docMarks, refreshHistory]);

  // ゆっくり変換の一覧を問い合わせる。待っているものがあるあいだは 10 秒ごと。
  // 一覧から消えたもの（終わって保存されたもの）があれば、「これまでの変換」を読み直して知らせる
  const jobsRef = useRef<Job[]>([]);
  const refreshJobs = useCallback(() => {
    listJobs()
      .then((next) => {
        const prev = jobsRef.current;
        jobsRef.current = next;
        setJobs(next);
        const finished = prev.filter(
          (p) => p.status !== "error" && !ownJobsRef.current.has(p.id) && !next.some((n) => n.id === p.id),
        );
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
      handleOpen(next.document_id, `${next.source_name} の変換が終わったので、結果を開きました。`);
    } else {
      setAnnouncement(
        `${next.source_name} の変換が終わりました。ページ上部のお知らせの「結果を表示」で開けます。`,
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
  // 偽の LLM（開発用）だけを選べるようにするか（fakeFlag）
  const [fakeOn] = useState(fakeFlag);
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
  const billed = true;
  // 1 件あたりの上限額（円）。選択はブラウザに保存する
  const [confirmLimit, setConfirmLimit] = useState(() => {
    const v = Number(localStorage.getItem("confirmLimit"));
    return CONFIRM_LIMITS.includes(v) ? v : DEFAULT_CONFIRM_LIMIT;
  });
  const [confirm, setConfirm] = useState<Confirm | null>(null);

  /** 確認の欄で「やめる」。押したボタンへフォーカスを戻す */
  function cancelConfirm() {
    const where = confirm?.where;
    setConfirm(null);
    setAnnouncement("やめました。");
    if (where === "chat") instructionRef.current?.focus();
  }

  function changeConfirmLimit(v: number) {
    setConfirmLimit(v);
    localStorage.setItem("confirmLimit", String(v));
  }

  /** 実行の前に料金を確かめる。見積もりの高い方が 1 件あたりの上限額を超えたら確認の欄を出し、
   * 超えなければすぐ実行する（見積もりがまだないときも、すぐ実行する） */
  function guardCost(
    where: Confirm["where"],
    range: { jpy_low: number; jpy_high: number } | null,
    action: string,
    note: string | undefined,
    run: () => void,
    isBilled = billed,
  ) {
    if (!isBilled) return run();
    if (range && range.jpy_high > confirmLimit) {
      setConfirm({
        where,
        message: `${jpyRange(range.jpy_low, range.jpy_high)}かかる見込みです（1 件あたりの上限額 ${confirmLimit} 円を超えています）。`,
        note,
        okLabel: `このまま${action}`,
        onOk: () => {
          setConfirm(null);
          run();
        },
      });
      return;
    }
    setConfirm(null);
    run();
  }

  /** 確認の欄に添える、安くする方法。ほかのモデルの見積もり（by_model）から、いちばん安いものを 1 つ */
  function cheaperNote(
    byModel: Record<string, { jpy_low: number; jpy_high: number }> | undefined,
    high: number,
    batchHalf: { jpy_low: number; jpy_high: number } | null,
  ) {
    const ways: string[] = [];
    if (batchHalf) ways.push(`ゆっくり変換なら ${jpyRange(batchHalf.jpy_low, batchHalf.jpy_high)}`);
    const cheapest = models
      .filter((m) => m.id !== convertModel?.id && m.provider !== "fake" && byModel?.[m.id] && !modelProblem(m))
      .sort((a, b) => byModel![a.id].jpy_high - byModel![b.id].jpy_high)[0];
    if (cheapest && byModel![cheapest.id].jpy_high < high) {
      const r = byModel![cheapest.id];
      ways.push(`${cheapest.label} なら ${jpyRange(r.jpy_low, r.jpy_high)}（設定で変更）`);
    }
    return ways.length ? `安くする方法：${ways.join("／")}` : undefined;
  }
  /** モデルの一覧で、緑のチェック（API キー有効）を出すか */
  function showKeyCheck(m: ModelInfo) {
    return keyStatus(m) === "ok";
  }
  /** モデルの id から画面に出す名前。null は既定のモデル。一覧にない（止めた）モデルは「AI」 */
  function modelLabel(id: string | null | undefined) {
    const m = id ? models.find((x) => x.id === id) : models[0];
    return m?.label ?? (id && modelLabels[id]) ?? "AI";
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
  // 偽の LLM はキーを使わないので、案内しない
  const usingFake = convertModel?.provider === "fake";
  const hideKeyCard = usingFake;
  useEffect(() => {
    getConfig()
      .then((c) => {
        // 偽の LLM を使うときは、偽の LLM だけを選べるようにする（本物と取り違えて料金がかからないように）
        setModels(fakeOn ? (c.dev_models ?? []) : c.models);
        setSpeechModel((fakeOn ? c.dev_speech_model : c.speech_model) ?? null);
        setModelLabels(c.model_labels ?? {});
        setKeysEditable(c.keys_editable);
      })
      .catch(() => setModels([]));
  }, []);
  const waitingJobs = jobs.some((j) => j.status !== "error");
  // 通常の変換が進んでいるあいだは 3 秒ごと、ゆっくり変換だけなら 10 秒ごと
  const runningNow = jobs.some((j) => j.mode === "now" && j.status !== "error");
  useEffect(() => {
    if (!waitingJobs) return;
    const id = setInterval(refreshJobs, runningNow ? 3_000 : 10_000);
    return () => clearInterval(id);
  }, [waitingJobs, runningNow, refreshJobs]);

  async function handleCancelJob(job: Job) {
    try {
      await cancelJob(job.id);
      setAnnouncement(
        job.status === "error"
          ? `${job.source_name} の表示を消しました。`
          : job.mode === "now"
            ? `${job.source_name} の変換を取り消しています。終わったページは保存します。`
            : `${job.source_name} のゆっくり変換を取り消しました。`,
      );
    } catch (err) {
      setError({ where: "upload", title: "エラー：取り消し失敗", message: errorMessage(err) });
    }
    refreshJobs();
  }

  /** 一覧の「続ける」：止まった・失敗した変換を、残りの見込みの額まで承知して続ける */
  async function handleResumeJob(job: Job) {
    try {
      await resumeJob(job.id, billed || job.kind === "speech" ? (job.remaining_jpy ?? confirmLimit) : null);
      setAnnouncement(`${job.source_name} の変換を続けています。`);
    } catch (err) {
      setError({ where: "upload", title: "エラー：再開失敗", message: errorMessage(err) });
    }
    refreshJobs();
  }

  /** 一覧の「ここまでで終える」：終わったページまでで保存して、結果を開く */
  async function handleFinishJob(job: Job) {
    ownJobsRef.current.add(job.id); // ここで結果を開くので、「終わりました」のお知らせには出さない
    try {
      const done = await finishJob(job.id);
      refreshJobs();
      if (done?.document_id) {
        await handleOpen(
          done.document_id,
          job.kind === "speech"
            ? `${job.source_name} を、終わった区切りまでで音声ファイルにしました。`
            : `${job.source_name} の終わったページまでを保存しました。`,
        );
      } else {
        setAnnouncement(`${job.source_name} は 1 ページも終わっていなかったので、何も残しませんでした。料金はかかっていません。`);
      }
    } catch (err) {
      setError({ where: "upload", title: "エラー：保存失敗", message: errorMessage(err) });
      refreshJobs();
    }
  }

  /** 結果の欄の「残りのページの変換」「残りの翻訳」（表示している言語の版） */
  function handleRest() {
    const rest = doc?.rests.find((r) => r.lang === viewLang);
    if (!doc || !rest || restJobId) return;
    const high = rest.remaining_jpy;
    const range = high !== null ? { jpy_low: high, jpy_high: high } : null;
    guardCost("rest", range, rest.lang ? "翻訳" : "変換", undefined, () =>
      void runRest(doc.id, rest.job_id, rest.lang, approvedAmount(high)),
    );
  }

  async function runRest(docId: number, id: string, lang: string, limitJpy: number | null) {
    const verb = lang ? "翻訳" : "変換";
    setRestJobId(id);
    setCancelingRest(false);
    ownJobsRef.current.add(id);
    setError(null);
    setAnnouncement(lang ? "残りを翻訳しています。" : "残りのページを変換しています。");
    try {
      await resumeJob(id, limitJpy);
      refreshJobs();
      const job = await followJob(id);
      const d = await getDocument(docId);
      if (doc?.id === docId) showDocument(d, true);
      const left = d.rests.find((r) => r.lang === lang)?.remaining ?? 0;
      setAnnouncement(
        job?.status === "error"
          ? ""
          : left
            ? `残りの一部を${verb}して、新しい版にしました。まだ ${left} ${lang ? "区切り" : "ページ"}あります。`
            : `残りを${verb}して、新しい版にしました。`,
      );
      if (job?.status === "error") {
        setError({
          where: "result",
          title: `エラー：${verb}失敗`,
          message: job.error ?? `${verb}に失敗しました。`,
          hint: "終わったページの結果は、サーバーに残してあります（「進行中の変換」に出ます）。",
        });
      }
    } catch (err) {
      setError({ where: "result", title: "エラー：変換失敗", message: errorMessage(err) });
    } finally {
      setRestJobId(null);
      setCancelingRest(false);
      refreshJobs();
    }
  }

  async function cancelRest() {
    if (!restJobId) return;
    setCancelingRest(true);
    try {
      await cancelJob(restJobId);
      setAnnouncement("取り消しています。頼んでいる途中のページが終わったら、そこまでを新しい版にします。");
    } catch (err) {
      setCancelingRest(false);
      setError({ where: "result", title: "エラー：取り消し失敗", message: errorMessage(err) });
    }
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
    setViewLang("");
    setSourceLangOpen(false);
    setOtherLangOpen(false);
    setOtherLangResult(null);
    setNamedLangs([]);
    setConfirm((c) => (c?.where === "convert" ? c : null));
  }, [doc?.id]);

  // 翻訳の見積もり：翻訳の言語を選んだら、原文の使う版から出す（LLM は呼ばないので料金はかからない）
  const docId = doc?.id;
  const sourceVersionId = doc?.current_version_id;
  useEffect(() => {
    if (docId === undefined || sourceVersionId === undefined || viewLang === "") return;
    const controller = new AbortController();
    estimateTranslation(docId, viewLang, sourceVersionId, controller.signal)
      .then((e) => setTranslateEstimate({ lang: viewLang, versionId: sourceVersionId, estimate: e }))
      .catch(() => {}); // 見積もりが出なくても翻訳はできる
    return () => controller.abort();
  }, [docId, sourceVersionId, viewLang]);

  // 音声ファイルの見積もり：表示している版から出す（LLM は呼ばないので料金はかからない）
  const viewVersionId = view?.versionId;
  const speechModelId = speechModel?.id;
  useEffect(() => {
    if (docId === undefined || viewVersionId === undefined || !speechModelId) return;
    const controller = new AbortController();
    estimateSpeech(docId, viewVersionId, speechModelId, controller.signal)
      .then((e) => setSpeechEstimate({ versionId: viewVersionId, estimate: e }))
      .catch(() => {}); // 見積もりが出なくても作れる
    return () => controller.abort();
  }, [docId, viewVersionId, speechModelId]);

  // チャットの見積もり：表示している版と、選んでいるモデルから出す（LLM は呼ばないので料金はかからない）
  const [chatEstimateState, setChatEstimateState] = useState<
    { versionId: number; model: string | undefined; messages: number; estimate: ChatEstimate } | null
  >(null);
  const chatVersionId = view?.versionId;
  const chatMessageCount = doc?.messages.length ?? 0;
  useEffect(() => {
    if (docId === undefined || chatVersionId === undefined) return;
    const controller = new AbortController();
    const model = chatModel?.id;
    estimateChat(docId, chatVersionId, model, controller.signal)
      .then((e) => setChatEstimateState({ versionId: chatVersionId, model, messages: chatMessageCount, estimate: e }))
      .catch(() => undefined);
    return () => controller.abort();
  }, [docId, chatVersionId, chatModel?.id, chatMessageCount]);
  const chatPrice =
    chatEstimateState && chatEstimateState.versionId === chatVersionId && chatEstimateState.model === chatModel?.id
      ? chatEstimateState.estimate
      : null;

  // 翻訳ができたら、本文の見出しへ移る
  useEffect(() => {
    if (focusContentRef.current && view) {
      focusContentRef.current = false;
      contentHeadingRef.current?.focus();
    }
  });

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

  function handleConvert() {
    if (!file || converting) return;
    const e = estimateReady;
    const batch = effectiveUrgency === "batch";
    const range = e ? (batch ? { jpy_low: e.jpy_low / 2, jpy_high: e.jpy_high / 2 } : e) : null;
    const note =
      e && range
        ? cheaperNote(e.by_model, range.jpy_high, !batch && batchAvailable ? { jpy_low: e.jpy_low / 2, jpy_high: e.jpy_high / 2 } : null)
        : undefined;
    guardCost("convert", range, batch ? "ゆっくり変換" : "変換", note, () =>
      void runConvert(false, approvedAmount(range?.jpy_high ?? null)),
    );
  }

  /** 承知した額（円）。見込みが上限額までなら上限額、超えていて「このまま」を押したなら見込みの高い方。料金がかからないなら null */
  function approvedAmount(high: number | null) {
    if (!billed) return null;
    return Math.max(confirmLimit, high ?? 0);
  }

  async function runConvert(allowDuplicate = false, limitJpy: number | null = null) {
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
    ownJobsRef.current.add(id);
    setCancelingJob(false);
    setConverting(true);
    setError(null);
    setAnnouncement(`${source.name} を変換しています。1 ページあたり数十秒かかります。`);
    try {
      await startConvert(source, id, provider, convertModel?.id, limitJpy, allowDuplicate);
      refreshJobs();
      const job = await followJob(id);
      if (job === null) {
        // 1 ページも終わらないうちに取り消した
        setAnnouncement(`${source.name} の変換を取り消しました。料金はかかっていません。`);
        return;
      }
      if (job.status === "error") {
        setError({
          where: "upload",
          title: "エラー：変換失敗",
          message: job.error ?? "変換に失敗しました。",
          hint: "終わったページの結果は、サーバーに残してあります（「進行中の変換」に出ます）。",
        });
        setAnnouncement("");
        return;
      }
      const d = await getDocument(job.document_id as number);
      setDocSource(source);
      showDocument(d, true);
      const partial = job.done < (job.total ?? 0);
      setAnnouncement(
        partial
          ? `変換を終えました。終わった ${job.done} ${pageUnit(source.name)}までを保存しました。料金は ${costLabel(d.conversion_cost)} でした。残りは結果の欄の「残りのページの変換」で変換できます。`
          : `変換が終わりました。料金は ${costLabel(d.conversion_cost)} でした。`,
      );
    } catch (err) {
      if (err instanceof ApiError && err.status === 423) {
        // 同じファイルを変換中（別のタブなど）。もう一度変換するかを確かめる
        setConfirm({
          where: "convert",
          message: `${err.message}もう一度変換しますか？（料金がもう一度かかります）`,
          okLabel: "再変換",
          onOk: () => {
            setConfirm(null);
            void runConvert(true, limitJpy);
          },
        });
        setAnnouncement("");
        return;
      }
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
      setCancelingJob(false);
      refreshJobs();
    }
  }

  /** 変換の仕事が終わる（done・error）か、止まる（paused）か、消える（何も残さず取り消した）まで待つ。消えたら null */
  async function waitForJob(id: string): Promise<Job | null> {
    for (;;) {
      await new Promise((r) => setTimeout(r, 1000));
      try {
        const job = await getJob(id);
        if (job.status === "done" || job.status === "error" || job.status === "paused") return job;
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) return null;
        // 通信の途切れ（スリープなど）は、次の問い合わせで確かめ直す
      }
    }
  }

  /** waitForJob に加えて、承知した額で止まったら「続ける／ここまでで終える」を聞く。終えたら（done・error）その仕事、何も残らなければ null */
  async function followJob(id: string): Promise<Job | null> {
    for (;;) {
      const job = await waitForJob(id);
      if (job?.status !== "paused") return job;
      setAnnouncement("");
      const choice = await new Promise<"continue" | "finish">((resolve) => {
        pauseChoiceRef.current = resolve;
        setPausedJob(job);
      });
      pauseChoiceRef.current = null;
      try {
        if (choice === "finish") {
          setAnnouncement("終わったページまでを保存しています。");
          return await finishJob(id);
        }
        await resumeJob(id, billed || job.kind === "speech" ? job.remaining_jpy : null);
        setAnnouncement("変換を続けています。");
      } finally {
        setPausedJob(null);
      }
    }
  }

  /** このタブで進めている変換を取り消す。頼んでいる途中のページは終わるのを待ち、そこまでを保存する */
  async function cancelConvert() {
    if (!jobId) return;
    setCancelingJob(true);
    try {
      await cancelJob(jobId);
      setAnnouncement("取り消しています。頼んでいる途中のページが終わったら、そこまでを保存します。");
    } catch (err) {
      setCancelingJob(false);
      setError({ where: "upload", title: "エラー：取り消し失敗", message: errorMessage(err) });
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
      const number = d.versions.find((v) => v.id === versionId)?.number;
      setAnnouncement(`第${number}版を使います。表示とダウンロード、次の修正はこの版になります。`);
    } catch (err) {
      setError({ where: "result", title: "エラー：版の切り替え失敗", message: errorMessage(err) });
    } finally {
      setSwitchingVersion(false);
    }
  }

  /** 原文の言語を直す（判定が外れたとき）。本文の lang 属性と、翻訳の選択肢が変わる */
  async function handleSourceLang(code: string) {
    if (!doc || code === doc.source_lang) return;
    setError(null);
    try {
      const d = await setSourceLang(doc.id, code);
      showDocument(d, false);
      if (viewLang === code) setViewLang(""); // 原文と同じ言語になったら、その言語は選べなくなる
      setAnnouncement(`原文の言語を${sourceLangInfo(code).label}にしました。`);
    } catch (err) {
      setError({ where: "result", title: "エラー：原文の言語の変更失敗", message: errorMessage(err) });
    }
  }

  /** 「ほかの言語」：入れた名前の言語を確かめる。分かれば選択肢に足して、その言語を表示する */
  async function handleOtherLang(e?: FormEvent, name = otherLangName.trim()) {
    e?.preventDefault();
    if (!doc || !name || otherLangBusy) return;
    // 選択肢にある言語の名前なら、確かめずにその言語にする
    const known = Object.entries(LANGS).find(([code, f]) => code !== "" && f.label === name);
    if (known) return pickNamedLang(known[0], doc.source_lang);
    setOtherLangBusy(true);
    setOtherLangResult(null);
    setAnnouncement(`「${name}」を確かめています。`);
    try {
      const r = await nameLanguage(doc.id, name, provider, chatModel?.id);
      showDocument(r.document, false);
      if (r.status === "known" && r.code) {
        if (r.language) registerLanguage(r.language);
        pickNamedLang(r.code, r.document.source_lang, name);
      } else if (r.status === "ambiguous") {
        setOtherLangResult({ kind: "ambiguous", name, candidates: r.candidates });
        setAnnouncement(`「${name}」には書き方がいくつかあります。どれにするか選んでください。`);
      } else {
        setOtherLangResult({ kind: "unknown", name });
        setAnnouncement(`「${name}」という言語は見つかりませんでした。`);
      }
    } catch (err) {
      setError({ where: "result", title: "エラー：言語の確認失敗", message: errorMessage(err) });
      setAnnouncement("");
    } finally {
      setOtherLangBusy(false);
    }
  }

  /** 確かめた言語を選択肢に足して表示する。原文と同じ言語なら選べない */
  function pickNamedLang(code: string, sourceLang: string, name = LANGS[code]?.label ?? code) {
    if (code === sourceLang) {
      setOtherLangResult({ kind: "same", name });
      setAnnouncement(`「${name}」は原文と同じ言語です。`);
      return;
    }
    setOtherLangResult(null);
    setOtherLangName("");
    setOtherLangOpen(false);
    if (!LANG_ORDER.includes(code)) setNamedLangs((prev) => (prev.includes(code) ? prev : [...prev, code]));
    changeViewLang(code);
  }

  /** 表示する言語を変える。直しかけのページがあれば、先に保存するか、やめるかを選んでもらう */
  function changeViewLang(next: Lang) {
    if (!doc || next === viewLang) return;
    if (editing && editing.text !== editing.original) {
      const name = pageName(editing.page, hasMarkers);
      setError({
        where: "edit",
        title: `${name}の修正が保存されていません`,
        message: `言語を切り替える前に、${name}を「保存」するか「やめる」を押してください。`,
      });
      return;
    }
    setEditing(null);
    setAllVersions(false);
    setViewLang(next);
    if (error?.where === "translate" || error?.where === "edit") setError(null);
    const label = (LANGS[next] ?? LANGS[""]).label;
    const number = currentNumber(doc, next);
    setAnnouncement(
      number !== null
        ? `${label}の第${number}版を表示しています。`
        : `${label}の読み上げテキストはまだありません。「${label}の読み上げテキスト作成」で作れます。`,
    );
  }

  /** 表示している言語の読み上げテキストを、原文の使う版から作る（その言語の新しい版になる） */
  function handleTranslate() {
    if (!doc || translateJob || viewLang === "") return;
    const note = translatePrice
      ? cheaperNote(translateEstimate?.estimate.by_model, translatePrice.jpy_high, null)
      : undefined;
    guardCost("translate", translatePrice, "作成", note, () =>
      void runTranslate(approvedAmount(translatePrice?.jpy_high ?? null)),
    );
  }

  async function runTranslate(limitJpy: number | null) {
    if (!doc || translateJob || viewLang === "") return;
    const docId = doc.id;
    const lang = viewLang;
    const label = langForms.label;
    const jobId = newJobId();
    setTranslateJob({ jobId, lang });
    setCancelingTranslate(false);
    ownJobsRef.current.add(jobId);
    setError(null);
    setAnnouncement(`${label}の読み上げテキストを作っています。終わったら読み上げでお知らせします。ページを閉じても続きます。`);
    try {
      await startTranslate(docId, lang, doc.current_version_id, provider, chatModel?.id, jobId, limitJpy);
      refreshJobs();
      const job = await followJob(jobId);
      if (job === null) {
        setAnnouncement(`${label}の読み上げテキストを作るのを取り消しました。料金はかかっていません。`);
        return;
      }
      if (job.status === "error") {
        setError({
          where: "translate",
          title: "エラー：翻訳失敗",
          message: job.error ?? "翻訳に失敗しました。",
          hint: job.done
            ? "終わった区切りの結果は、サーバーに残してあります（「進行中の変換」から続けられます）。"
            : "もう一度作成してください。",
        });
        setAnnouncement("");
        return;
      }
      const d = await getDocument(docId);
      showDocument(d, false);
      focusContentRef.current = true;
      const version = d.versions.find((v) => v.lang === lang && v.number === currentNumber(d, lang));
      const cost = version?.cost ? `、料金は${costLabel(version.cost)}です` : "";
      const partial = job.done < (job.total ?? 0);
      setAnnouncement(
        partial
          ? `${label}の読み上げテキストを、終わった ${job.done} 区切りまでで作りました（第${version?.number}版${cost}）。残りは「残りの翻訳」で作れます。`
          : `${label}の読み上げテキストを作りました。第${version?.number}版${cost}。`,
      );
    } catch (err) {
      if (err instanceof ApiError && err.status === 423) {
        setError({ where: "translate", title: "エラー：翻訳中", message: errorMessage(err) });
        setAnnouncement("");
        return;
      }
      const credit = isCreditExhausted(err);
      setError({
        where: "translate",
        title: credit ? CREDIT_TITLE : "エラー：翻訳失敗",
        message: errorMessage(err),
        hint: credit ? CREDIT_HINT : "もう一度作成してください。",
      });
      setAnnouncement("");
    } finally {
      setTranslateJob(null);
      setCancelingTranslate(false);
      refreshJobs();
    }
  }

  async function cancelTranslate() {
    if (!translateJob) return;
    setCancelingTranslate(true);
    try {
      await cancelJob(translateJob.jobId);
      setAnnouncement("取り消しています。頼んでいる途中の区切りが終わったら、そこまでで版にします。");
    } catch (err) {
      setCancelingTranslate(false);
      setError({ where: "translate", title: "エラー：取り消し失敗", message: errorMessage(err) });
    }
  }

  /** 音声ファイルを作れない理由（モデルがない・キーがない）。作れるなら null */
  function speechProblem(): string | null {
    if (!speechModel) return "音声ファイルを作るモデルが登録されていません（backend/models.yaml の speech: true）。";
    const status = keyStatus(speechModel);
    if (status === "missing" || status === "invalid") {
      const label = Array.isArray(keys) ? keys.find((k) => k.provider === speechModel.provider)?.label : undefined;
      return `音声ファイルを作るには、${label ?? speechModel.provider}の API キーが必要です（いまは${KEY_LABELS[status]}）。`;
    }
    return null;
  }

  /** 結果の欄の「音声ファイル作成」（表示している版を声にする） */
  function handleSpeech() {
    if (!doc || !view || speechJob) return;
    const problem = speechProblem();
    if (problem) {
      setError({ where: "speech", title: "エラー：音声ファイルを作れません", message: problem, hint: "設定（歯車）の「API キー」で入れてください。" });
      return;
    }
    const range = speechPrice;
    const versionId = view.versionId;
    guardCost("speech", range, "作成", undefined, () => void runSpeech(versionId, null, Math.max(confirmLimit, range?.jpy_high ?? 0)), true);
  }

  /** 「残りの音声ファイル作成」（途中で終えた音声ファイルの続き） */
  function handleSpeechRest() {
    if (!doc || !view || !viewAudio?.job_id || speechJob) return;
    const high = viewAudio.remaining_jpy;
    const range = high !== null ? { jpy_low: high, jpy_high: high } : null;
    const { job_id: id } = viewAudio;
    const versionId = view.versionId;
    guardCost("speech", range, "作成", undefined, () => void runSpeech(versionId, id, Math.max(confirmLimit, high ?? 0)), true);
  }

  /** 音声ファイルを作る。restJob を渡すと、途中で終えた仕事の続きを作る */
  async function runSpeech(versionId: number, restJob: string | null, limitJpy: number) {
    if (!doc) return;
    const docId = doc.id;
    const jobId = restJob ?? newJobId();
    setSpeechJob({ jobId, docId, versionId });
    setCancelingSpeech(false);
    ownJobsRef.current.add(jobId);
    setError(null);
    setAnnouncement(
      `${restJob ? "残りを音声にしています" : "音声ファイルを作っています"}。終わったら読み上げでお知らせします。ページを閉じても続きます。`,
    );
    try {
      if (restJob) await resumeJob(restJob, limitJpy);
      else await startSpeech(docId, versionId, speechModel?.id, jobId, limitJpy);
      refreshJobs();
      const job = await followJob(jobId);
      const d = await getDocument(docId);
      showDocument(d, false);
      if (job === null) {
        setAnnouncement("音声ファイルを作るのを取り消しました。料金はかかっていません。");
        return;
      }
      if (job.status === "error") {
        setError({
          where: "speech",
          title: "エラー：音声ファイルの作成失敗",
          message: job.error ?? "音声ファイルを作れませんでした。",
          hint: job.done
            ? "終わった区切りの音声は、サーバーに残してあります（「進行中の変換」から続けられます）。"
            : "もう一度「音声ファイル作成」を押してください。",
        });
        setAnnouncement("");
        return;
      }
      const audio = d.audio.find((a) => a.version_id === versionId);
      const length = audio?.seconds ? `（${durationLabel(audio.seconds)}）` : "";
      setAnnouncement(
        audio?.missing
          ? `音声ファイルを、終わった区切りまでで作りました${length}。残りは「残りの音声ファイル作成」で作れます。`
          : `音声ファイルを作りました${length}。`,
      );
      requestAnimationFrame(() => document.getElementById("audio-download")?.focus());
    } catch (err) {
      const busy = err instanceof ApiError && (err.status === 423 || err.status === 409);
      const credit = isCreditExhausted(err);
      setError({
        where: "speech",
        title: credit ? CREDIT_TITLE : busy ? "エラー：音声ファイルの作成中" : "エラー：音声ファイルの作成失敗",
        message: errorMessage(err),
        hint: credit ? CREDIT_HINT : busy ? undefined : "もう一度「音声ファイル作成」を押してください。",
      });
      setAnnouncement("");
    } finally {
      setSpeechJob(null);
      setCancelingSpeech(false);
      refreshJobs();
    }
  }

  async function cancelSpeech() {
    if (!speechJob) return;
    setCancelingSpeech(true);
    try {
      await cancelJob(speechJob.jobId);
      setAnnouncement("取り消しています。頼んでいる途中の区切りが終わったら、そこまでで音声ファイルにします。");
    } catch (err) {
      setCancelingSpeech(false);
      setError({ where: "speech", title: "エラー：取り消し失敗", message: errorMessage(err) });
    }
  }

  function handleChat(e?: FormEvent) {
    e?.preventDefault();
    const text = instruction.trim();
    if (!doc || !view || !text || sending) return;
    guardCost("chat", chatPrice, "送信", undefined, () => void runChat(text));
  }

  async function runChat(text: string) {
    if (!doc || !view || sending) return;
    setPendingInstruction(text);
    setError(null);
    setAnnouncement(`${chatModel?.label ?? "AI"} が考えています。`);
    setInstruction("");
    try {
      const r = await sendChat(doc.id, text, view.versionId, provider, chatModel?.id);
      showDocument(r.document, false);
      setAnnouncement(
        r.changed ? `${r.reply} 第${currentNumber(r.document, viewLang)}版を作り、この版を使います。` : r.reply,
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
    if (!doc || !view || savingEdit || editing?.page === page) return;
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
    const text = rawPageBody(view.text, page, textLang);
    setEditing({ page, base: view.versionId, text, original: text });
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
      const nextNumber = currentNumber(next, viewLang);
      const changed = nextNumber !== view?.number;
      showDocument(next, false);
      closeEdit(editing.page);
      setAnnouncement(
        changed ? `${name}を直して、第${nextNumber}版を作りました。この版を使います。` : `${name}は変わっていません。`,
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
  // チャットのやりとりは、表示している言語の版に対するものだけを出す
  const viewMessages = doc ? doc.messages.filter((m) => (m.base_lang ?? "") === viewLang) : [];
  const messageCount = viewMessages.length + (pendingInstruction ? 1 : 0);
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
  const shownText = view ? applyReadingStyle(view.text, readingStyle, textLang) : "";
  const hasPageImages = !!doc && doc.page_images.length > 0;
  const segments = textSegments(shownText, textLang);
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
    localStorage.setItem(fakeOn ? "fakeModel" : "model", id);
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
  // 版は表示している言語のものだけ
  const latestVersion = viewVersions.length ? Math.max(...viewVersions.map((v) => v.number)) : 0;
  // 版は新しい順。ふだんは最新の版と、使っている版（古いものを選んでいるとき）だけを出す
  const newestFirst = [...viewVersions].reverse();
  const shownVersions = allVersions
    ? newestFirst
    : newestFirst.filter((v, i) => i === 0 || v.id === view?.versionId);
  const hiddenVersionCount = newestFirst.length - shownVersions.length;
  const currentVersionInfo = viewVersions.find((v) => v.id === view?.versionId);
  const versionHelp = doc
    ? (viewVersions.length < 2
        ? "チャットで直すと新しい版ができ、ここで使う版を選べるようになります。"
        : `全${viewVersions.length}版。表示・ダウンロード・次の修正は、選んだ版になります。古い版も消えずに残ります。`) +
      (currentVersionInfo ? `（第${currentVersionInfo.number}版は${formatDate(currentVersionInfo.created_at)}に作成）` : "")
    : "";
  // 料金の内訳：言語ごと・版ごと
  const langCosts = doc ? costsByLanguage(doc, modelLabel) : [];
  const viewCost = langCosts.find((l) => l.lang === viewLang);
  // 言語の選択肢：原文、決まった言語（原文と同じ言語は除く）、名前で指定した言語（翻訳があるもの・確かめたもの）
  const langOptions: Lang[] = doc
    ? [
        ...LANG_ORDER,
        ...doc.translations.map((t) => t.lang),
        ...namedLangs,
        ...(viewLang ? [viewLang] : []),
      ].filter((lang, i, all) => all.indexOf(lang) === i && (lang === "" || (lang !== doc.source_lang && lang in LANGS)))
    : [];
  const contentNote =
    doc && PAGED_SUFFIXES.includes(suffixOf(doc.source_name))
      ? `${doc.pages ? `${doc.pages}${doc.page_unit}・` : ""}${textForms.markerExample(kindOfUnit(doc.page_unit))}の行が区切りです`
      : "";

  const waitingCount = jobs.filter((j) => j.status !== "error" && j.id !== jobId).length;
  const estimateReady = estimateState.state === "ready" ? withModel(estimateState.estimate) : null;
  const tabsShown = pagesTab; // タブは 2 つあるときだけ出す

  function focusJobsHeading() {
    const h = document.getElementById("jobs-heading");
    h?.scrollIntoView({ block: "start" });
    h?.focus({ preventScroll: true });
  }

  // 翻訳の見積もり（設定で選んだモデルの料金）
  const translatePrice =
    translateEstimate && doc && translateEstimate.lang === viewLang && translateEstimate.versionId === doc.current_version_id
      ? (chatModel && translateEstimate.estimate.by_model[chatModel.id]) || translateEstimate.estimate
      : null;
  const translatingHere = translateJob !== null && translateJob.lang === viewLang;
  // 表示している言語の版の、まだ変換（翻訳）していない残り
  const viewRest = doc?.rests.find((r) => r.lang === viewLang) ?? null;
  // 表示している版の音声ファイルと、それを作る仕事
  const viewAudio = doc && view ? (doc.audio.find((a) => a.version_id === view.versionId) ?? null) : null;
  const speechPrice = speechEstimate && view && speechEstimate.versionId === view.versionId ? speechEstimate.estimate : null;
  // このタブで、開いている文書の音声ファイルを作っているところ
  const speechHere = speechJob !== null && speechJob.docId === doc?.id;
  const speechPaused = speechHere && pausedJob?.id === speechJob?.jobId;
  const speechTarget = (() => {
    const v = speechJob && doc?.versions.find((x) => x.id === speechJob.versionId);
    return v ? `${v.lang ? (LANGS[v.lang]?.label ?? v.lang) : "原文"}の第${v.number}版` : "";
  })();
  const audioName = doc && view ? downloadName(doc, viewLang, view.number).replace(/\.txt$/, ".mp3") : "";
  // 「音声ファイル作成」の説明（マウスを載せたときと、読み上げのときに出す）
  const speechNote = speechPrice
    ? `${durationLabel(speechPrice.seconds)}の音声になる見込みです。料金の目安：${jpyRange(speechPrice.jpy_low, speechPrice.jpy_high)}（${speechModel?.label ?? "AI"}）`
    : `モデル：${speechModel?.label ?? "なし"}`;
  // 音声ファイルを作れるか（モデルがあり、その会社の API キーが未設定・無効でない）。作れなければボタンを出さない
  const speechAvailable = speechProblem() === null;
  // 結果の欄にいつも出す、音声のモデル（作る前は使うモデルと見込み、作ったあとは作ったモデル）
  const speechLine =
    viewAudio?.seconds != null
      ? `音声：${durationLabel(viewAudio.seconds)}${viewAudio.missing ? "（途中まで）" : ""}・${viewAudio.model ? modelLabel(viewAudio.model) : "モデル不明"}で作成`
      : speechPrice
        ? `音声：${durationLabel(speechPrice.seconds)}・${jpyRange(speechPrice.jpy_low, speechPrice.jpy_high)}（${speechModel?.label ?? "AI"}）`
        : `音声：${speechModel?.label ?? "モデルなし"}`;
  const speechPanel = doc && view && (speechHere || viewAudio?.job_id || confirm?.where === "speech" || error?.where === "speech") && (
    <div className="rest-box">
      {speechHere ? (
        <>
          <ProgressView
            title={`${speechTarget}の音声ファイルを${speechPaused ? "作るのを一時停止中" : "作成中"}`}
            progress={speechPaused && pausedJob && speechProgress ? { ...speechProgress, done: pausedJob.done } : speechProgress}
            elapsed={speechElapsed}
            waitingText="準備しています…"
            note="終わったら、読み上げでお知らせします。ページを閉じても続きます。"
          />
          {speechPaused && pausedJob ? (
            <PauseBox job={pausedJob} onChoose={(c) => pauseChoiceRef.current?.(c)} />
          ) : (
            <div className="progress-actions">
              <button
                type="button"
                className="button secondary small"
                onClick={cancelSpeech}
                disabled={cancelingSpeech}
                aria-describedby="cancel-speech-note"
              >
                {cancelingSpeech ? "取り消し中…" : "取り消し"}
              </button>
              <span id="cancel-speech-note" className="muted small">
                終わった区切りまでで音声ファイルにします
              </span>
            </div>
          )}
        </>
      ) : viewAudio?.job_id ? (
        viewAudio.status === "done" ? (
          <>
            <p id="audio-rest-note">
              まだ音声にしていない区切りが {viewAudio.missing} あります
              {viewAudio.remaining_jpy !== null ? `（見込み 約 ${formatJpy(viewAudio.remaining_jpy)} 円）` : ""}。
            </p>
            {speechAvailable && (
              <button
                type="button"
                className="button secondary small"
                aria-describedby="audio-rest-note"
                disabled={speechJob !== null}
                onClick={handleSpeechRest}
              >
                残りの音声ファイル作成
              </button>
            )}
          </>
        ) : (
          <p>
            {viewAudio.status === "paused" || viewAudio.status === "error"
              ? "この版の音声ファイルの作成が止まっています（「進行中の変換」から続けられます）。"
              : "この版の音声ファイルを作っています（「進行中の変換」に出ます）。"}
          </p>
        )
      ) : null}
      {confirm?.where === "speech" && <ConfirmBox confirm={confirm} onCancel={cancelConfirm} />}
      {error?.where === "speech" && <ErrorCard error={error} />}
    </div>
  );
  const translateCostText = translatePrice
    ? `料金の目安：${jpyRange(translatePrice.jpy_low, translatePrice.jpy_high)}（${chatModel?.label ?? "AI"}）`
    : `モデル：${chatModel?.label ?? "AI"}`;
  // 「読み上げテキスト作成」ボタンの説明（マウスを載せたときと、読み上げのときに出す）
  const translateNote = doc ? `原文の第${doc.current_version}版から作ります。${translateCostText}` : "";
  // 翻訳を作る欄：まだない言語では本文の代わりに、ある言語では版の下に出す
  const translatePanel = doc && viewLang !== "" && (
    <div className={`translate-box${view ? " compact" : ""}`}>
      {translatingHere ? (
        <>
          <ProgressView
            title={`${langForms.label}の読み上げテキストを${pausedJob?.id === translateJob?.jobId ? "作るのを一時停止中" : "作成中"}`}
            progress={
              pausedJob && pausedJob.id === translateJob?.jobId && translateProgress
                ? { ...translateProgress, done: pausedJob.done }
                : translateProgress
            }
            elapsed={translateElapsed}
            waitingText="準備しています…"
            note="終わったら、本文の見出しに移動して読み上げでお知らせします。ページを閉じても続きます。"
          />
          {pausedJob && pausedJob.id === translateJob?.jobId ? (
            <PauseBox job={pausedJob} onChoose={(c) => pauseChoiceRef.current?.(c)} />
          ) : (
            <div className="progress-actions">
              <button
                type="button"
                className="button secondary small"
                onClick={cancelTranslate}
                disabled={cancelingTranslate}
                aria-describedby="cancel-translate-note"
              >
                {cancelingTranslate ? "取り消し中…" : "取り消し"}
              </button>
              <span id="cancel-translate-note" className="muted small">
                終わった区切りまでで版にします
              </span>
            </div>
          )}
        </>
      ) : (
        view && (
          <>
            <p className="translate-cost">{translateCostText}</p>
            <button
              type="button"
              className="button secondary small"
              disabled={translateJob !== null}
              onClick={handleTranslate}
            >
              原文の第{doc.current_version}版から再作成
            </button>
            {confirm?.where === "translate" && <ConfirmBox confirm={confirm} onCancel={cancelConfirm} />}
          </>
        )
      )}
      {error?.where === "translate" && <ErrorCard error={error} />}
    </div>
  );

  const chatPanel = doc && view && panelTab === "chat" && (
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
        指示すると、使う版（{viewLang ? `${langForms.label}の` : ""}第{view.number}版）をもとに新しい版を作ります。内容についての質問もできます。
      </p>

      <div className="examples" role="group" aria-label="指示の例">
        {EXAMPLES.map((ex) => (
          <button key={ex} type="button" className="chip" onClick={() => applyExample(ex)}>
            {ex}
          </button>
        ))}
      </div>

      {(viewMessages.length > 0 || pendingInstruction) && (
        // 欄の中だけがスクロールするので、キーボードでもスクロールできるようにフォーカスを受ける
        <ol className="chat-log" aria-label="やりとり" ref={chatLogRef} tabIndex={0}>
          {viewMessages.map((m) => (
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
              <span className="speaker">あなた（第{view.number}版に対して）</span>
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
          {billed && chatPrice && `（1 回 ${jpyRange(chatPrice.jpy_low, chatPrice.jpy_high)}）`}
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
        {confirm?.where === "chat" && <ConfirmBox confirm={confirm} onCancel={cancelConfirm} />}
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
            {usingFake && <p className="fake-llm-note">開発用：偽の LLM を使っています（料金はかかりません）</p>}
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
                {/* 1 件あたりの上限額：見込みの料金がこれを超えたら、実行の前に確かめる */}
                <fieldset className="settings-item" aria-describedby="confirm-limit-note">
                  <legend>1 件あたりの上限額</legend>
                  <p id="confirm-limit-note" className="muted settings-note">
                    1 件の変換・翻訳・チャットの見込みが超えたら、実行の前に確認
                  </p>
                  <div className="seg-options">
                    {CONFIRM_LIMITS.map((v) => (
                      <label key={v} className="seg-option">
                        <input
                          type="radio"
                          name="confirm-limit"
                          checked={confirmLimit === v}
                          onChange={() => changeConfirmLimit(v)}
                        />
                        {v} 円
                      </label>
                    ))}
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
                                placeholder={`${KEY_PREFIXES[k.provider]?.[0] ?? ""}…`}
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
                            <p role="status" className="settings-hint">
                              {!keyEdit.error && unusualKey(k.provider, keyEdit.value)
                                ? `通常は ${KEY_PREFIXES[k.provider][0]} で始まるキー（このまま保存可）`
                                : ""}
                            </p>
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
            進行中の変換：{waitingCount} 件
          </a>
        )}
      </div>

      {/* ゆっくり変換が終わったことの目印（見える人向け。知らせは読み上げ領域で出す） */}
      {finishedJobs.length > 0 && (
        <div className="notice">
          <CheckIcon />
          <p className="notice-text">
            {finishedJobs.length === 1
              ? `${finishedJobs[0].source_name} の変換が終わりました。`
              : `${finishedJobs.length} 件の変換が終わりました。`}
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
                      {/* 1 行目にモデル、次の行に支払い方と急ぎ具合の小さな切り替え（チャットの欄と同じ順）。ゆっくり変換が使えないときは、急ぎ具合は出さない */}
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

          {confirm?.where === "convert" && <ConfirmBox confirm={confirm} onCancel={cancelConfirm} />}
          {converting && file && (
            <div className="progress-panel">
              <ProgressView
                title={pausedJob && pausedJob.id === jobId ? "一時停止中" : "変換中"}
                progress={pausedJob && pausedJob.id === jobId && progress ? { ...progress, done: pausedJob.done } : progress}
                elapsed={elapsed}
                estimate={estimate(pages, pageUnit(file.name))}
                waitingText="準備しています…"
                note="終わったら、結果の見出しに移動して読み上げでお知らせします。工程が変わったときも読み上げます。ページを閉じても変換は続きます。"
              />
              {pausedJob && pausedJob.id === jobId ? (
                <PauseBox job={pausedJob} onChoose={(c) => pauseChoiceRef.current?.(c)} />
              ) : (
              <div className="progress-actions">
                <button
                  type="button"
                  className="button secondary small"
                  onClick={cancelConvert}
                  disabled={cancelingJob}
                  aria-describedby="cancel-convert-note"
                >
                  {cancelingJob ? "取り消し中…" : "取り消し"}
                </button>
                <span id="cancel-convert-note" className="muted small">
                  終わったページは保存します（その分の料金はかかります）
                </span>
              </div>
              )}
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

            {/* この文書について：言語・料金・変換時間・版・ダウンロード */}
            <div className="doc-box">
              {/* 言語：原文と、翻訳（作っていない言語も選べる。選ぶと「読み上げテキスト作成」ボタンを出す） */}
              <div className="lang-row">
                <fieldset className="seg lang-picker">
                  <legend>言語</legend>
                  <div className="seg-options">
                    {/* 原文と同じ言語は出さない（日本語の文書なら「日本語」、英語の文書なら「英語」）。
                        名前で指定した言語は、決まった言語のあと */}
                    {langOptions.map((lang) => (
                      <label key={lang || "source"} className="seg-option">
                        <input
                          type="radio"
                          name="view-lang"
                          checked={viewLang === lang}
                          onChange={() => changeViewLang(lang)}
                        />
                        {LANGS[lang]?.label ?? lang}
                      </label>
                    ))}
                  </div>
                </fieldset>
                <button
                  type="button"
                  className="link-button"
                  aria-expanded={otherLangOpen}
                  aria-controls="other-lang"
                  onClick={() => {
                    setOtherLangOpen(!otherLangOpen);
                    setOtherLangResult(null);
                  }}
                >
                  ほかの言語
                </button>
              </div>
              {otherLangOpen && (
                <div id="other-lang" className="other-lang">
                  <form className="other-lang-form" onSubmit={(e) => handleOtherLang(e)}>
                    <label htmlFor="other-lang-name">言語の名前</label>
                    <input
                      id="other-lang-name"
                      type="text"
                      maxLength={30}
                      placeholder="例：タイ語、Tiếng Việt"
                      value={otherLangName}
                      aria-describedby="other-lang-note"
                      onChange={(e) => setOtherLangName(e.target.value)}
                    />
                    <button
                      type="submit"
                      className="button secondary small"
                      disabled={otherLangBusy || !otherLangName.trim()}
                    >
                      {otherLangBusy && <SpinnerIcon />}
                      確かめる
                    </button>
                  </form>
                  <p id="other-lang-note" className="other-lang-note">
                    AI（軽いモデル）で確かめます。約 0.01 円。前に確かめた名前は 0 円
                  </p>
                  {otherLangResult?.kind === "unknown" && (
                    <p className="other-lang-result">「{otherLangResult.name}」という言語は見つかりませんでした。</p>
                  )}
                  {otherLangResult?.kind === "same" && (
                    <p className="other-lang-result">「{otherLangResult.name}」は原文と同じ言語です。</p>
                  )}
                  {otherLangResult?.kind === "ambiguous" && (
                    <fieldset className="seg other-lang-candidates">
                      <legend>書き方</legend>
                      <div className="seg-options">
                        {otherLangResult.candidates.map((c) => (
                          <label key={c} className="seg-option">
                            <input
                              type="radio"
                              name="other-lang-candidate"
                              checked={false}
                              disabled={otherLangBusy}
                              onChange={() => handleOtherLang(undefined, c)}
                            />
                            {c}
                          </label>
                        ))}
                      </div>
                    </fieldset>
                  )}
                </div>
              )}
              <dl className="doc-meta">
                {/* 1 行目は料金の合計（すべての言語）。2 行目は、いま選んでいる言語のことだけ */}
                <div className="meta-item meta-total">
                  <dt>料金（合計）</dt>
                  <dd>
                      <>
                        <strong className="cost-big">約 {formatJpy(doc.total_jpy)} 円</strong>
                        <span className="cost-usd">（{doc.total_usd.toFixed(4)} ドル）</span>
                      </>
                  </dd>
                </div>
                {langCosts.length > 1 && viewCost && (
                  <div className="meta-item">
                    <dt>{viewLang ? `${langForms.label}の料金` : "原文の料金"}</dt>
                    <dd>{yen(viewCost.subtotal)}</dd>
                  </div>
                )}
                {view && (
                  <div className="meta-item">
                    <dt>モデル</dt>
                    <dd>{modelLabel(versionModel(doc, currentVersionInfo))}</dd>
                  </div>
                )}
                {viewLang === "" && doc.conversion_seconds !== null && (
                  <div className="meta-item">
                    <dt>変換時間</dt>
                    <dd>
                      {formatDuration(doc.conversion_seconds)}
                      {runNote(doc.conversion_cost)}
                    </dd>
                  </div>
                )}
                {viewLang === "" && (
                  <div className="meta-item">
                    <dt>原文の言語</dt>
                    <dd>
                      {sourceLangInfo(doc.source_lang).label}
                      {doc.source_lang_detected ? "" : "（推定）"}
                      <button
                        type="button"
                        className="link-button meta-change"
                        aria-expanded={sourceLangOpen}
                        aria-controls="source-lang-picker"
                        onClick={() => setSourceLangOpen(!sourceLangOpen)}
                      >
                        変更<span className="visually-hidden">（原文の言語）</span>
                      </button>
                    </dd>
                  </div>
                )}
                {currentVersionInfo && (
                  <div className="meta-item">
                    <dt>文字数</dt>
                    <dd>{charsLabel(currentVersionInfo.chars)}</dd>
                  </div>
                )}
                {viewVersions.length === 1 && (
                  <div className="meta-item">
                    <dt>版</dt>
                    <dd>
                      {viewLang
                        ? `第1版（原文の第${viewVersions[0].parent_number}版から作成）`
                        : "第1版（変換したもの）"}
                    </dd>
                  </div>
                )}
              </dl>
              {viewLang === "" && sourceLangOpen && (
                <fieldset id="source-lang-picker" className="seg source-lang-picker">
                  <legend>原文の言語</legend>
                  <div className="seg-options">
                    {SOURCE_LANGS.map((l) => (
                      <label key={l.code} className="seg-option">
                        <input
                          type="radio"
                          name="source-lang"
                          checked={doc.source_lang === l.code}
                          onChange={() => handleSourceLang(l.code)}
                        />
                        {l.label}
                      </label>
                    ))}
                  </div>
                </fieldset>
              )}
              {viewVersions.length >= 2 && (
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
                          checked={view?.versionId === v.id}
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
              {pausedJob && translateJob && pausedJob.id === translateJob.jobId && !translatingHere && (
                // 別の言語を表示しているあいだに、翻訳が止まったとき
                <PauseBox job={pausedJob} showName onChoose={(c) => pauseChoiceRef.current?.(c)} />
              )}
              {view && viewRest && (
                <div className="rest-box">
                  {restJobId === viewRest.job_id ? (
                    pausedJob && pausedJob.id === restJobId ? (
                      <PauseBox job={pausedJob} onChoose={(c) => pauseChoiceRef.current?.(c)} />
                    ) : (
                      <>
                        <ProgressView
                          compact
                          progress={restProgress}
                          waitingText={viewRest.lang ? "残りを翻訳しています" : "残りのページを変換しています"}
                        />
                        <div className="progress-actions">
                          <button
                            type="button"
                            className="button secondary small"
                            onClick={cancelRest}
                            disabled={cancelingRest}
                            aria-describedby="cancel-rest-note"
                          >
                            {cancelingRest ? "取り消し中…" : "取り消し"}
                          </button>
                          <span id="cancel-rest-note" className="muted small">
                            終わった分は新しい版にします
                          </span>
                        </div>
                      </>
                    )
                  ) : viewRest.status === "done" ? (
                    <>
                      <p id="rest-note">
                        {viewRest.lang
                          ? `まだ翻訳していない区切りが ${viewRest.remaining} あります`
                          : `まだ変換していないページが ${viewRest.remaining} ${doc.page_unit}あります`}
                        {viewRest.remaining_jpy !== null ? `（見込み 約 ${formatJpy(viewRest.remaining_jpy)} 円）` : ""}。
                      </p>
                      <button
                        type="button"
                        className="button secondary small"
                        aria-describedby="rest-note"
                        disabled={restJobId !== null}
                        onClick={handleRest}
                      >
                        {viewRest.lang ? "残りの翻訳" : "残りのページの変換"}
                      </button>
                    </>
                  ) : (
                    <p>
                      {viewRest.status === "paused" || viewRest.status === "error"
                        ? `残りの${viewRest.lang ? "翻訳" : "変換"}が止まっています（「進行中の変換」から続けられます）。`
                        : `残りを${viewRest.lang ? "翻訳" : "変換"}しています（「進行中の変換」に出ます）。`}
                    </p>
                  )}
                  {confirm?.where === "rest" && <ConfirmBox confirm={confirm} onCancel={cancelConfirm} />}
                </div>
              )}
              {view && translatePanel}
              {speechPanel}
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
                <div id="info-cost" className="disclosure-panel" hidden={!infoOpen.cost}>
                  <CostTable langs={langCosts} rate={doc.conversion_cost.usd_jpy_rate} />
                </div>
                <p id="info-version" className="disclosure-panel" hidden={!infoOpen.version}>
                  {versionHelp}
                </p>
              </div>

              <div className="doc-actions">
                <div className="result-actions">
                  {!view && viewLang !== "" && (
                    <button
                      type="button"
                      className="button primary"
                      title={translateNote}
                      aria-describedby="translate-note"
                      disabled={translateJob !== null}
                      onClick={handleTranslate}
                    >
                      {translatingHere && <SpinnerIcon />}
                      {langForms.label}の読み上げテキスト作成
                    </button>
                  )}
                  {view && (
                    <button
                      type="button"
                      className="button primary"
                      onClick={() => downloadText(downloadName(doc, viewLang, view.number), shownText)}
                    >
                      <DownloadIcon />
                      <DownloadLabel>
                        読み上げテキスト
                        <span className="visually-hidden">
                          をダウンロード（{downloadName(doc, viewLang, view.number)}）
                        </span>
                      </DownloadLabel>
                    </button>
                  )}
                  {view && viewAudio?.seconds != null && (
                    <a
                      id="audio-download"
                      className="button secondary button-link"
                      href={audioUrl(doc.id, view.versionId, viewAudio.created_at)}
                      download={audioName}
                    >
                      <DownloadIcon />
                      <DownloadLabel>
                        音声ファイル
                        <span className="visually-hidden">
                          をダウンロード（{audioName}、{durationLabel(viewAudio.seconds)}
                          {viewAudio.missing ? "、途中まで" : ""}）
                        </span>
                      </DownloadLabel>
                    </a>
                  )}
                  {view && speechAvailable && viewAudio?.seconds == null && !viewAudio?.job_id && !(speechHere && speechJob?.versionId === view.versionId) && (
                    <button
                      type="button"
                      className="button secondary"
                      title={speechNote}
                      aria-describedby="speech-note"
                      disabled={speechJob !== null}
                      onClick={handleSpeech}
                    >
                      音声ファイル作成
                    </button>
                  )}
                  {doc.has_original && (
                    // 元の入力ファイル（見比べたり、別の方法で読んだりするため）
                    <a
                      className="button secondary button-link"
                      href={originalUrl(doc.id, doc.created_at)}
                      download={doc.source_name}
                    >
                      <DownloadIcon />
                      <DownloadLabel>
                        元のファイル
                        <span className="visually-hidden">をダウンロード（{doc.source_name}）</span>
                      </DownloadLabel>
                    </a>
                  )}
                  {!pagesTab && view && (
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
                {!view && confirm?.where === "translate" && (
                  <ConfirmBox confirm={confirm} onCancel={cancelConfirm} />
                )}
                {/* ダウンロードされるファイル名（読み上げではボタンの名前に入れてある） */}
                {!view && viewLang !== "" && (
                  <span id="translate-note" className="visually-hidden">
                    {translateNote}
                  </span>
                )}
                <p className="download-names" aria-hidden="true">
                  {view ? truncateMiddle(downloadName(doc, viewLang, view.number), 28) : viewLang && translateCostText}
                  {doc.has_original && <>{(view || viewLang) && "　"}元：{truncateMiddle(doc.source_name, 28)}</>}
                </p>
                {/* 音声ファイルがあるとき（作ったモデル）か、作れるとき（使うモデルと見込み）だけ出す */}
                {view && (viewAudio?.seconds != null || speechAvailable) && (
                  <p id="speech-note" className="download-names">
                    {speechLine}
                    {/* 作る前は、読み上げで料金の文も伝える（見た目の行は短くしてある） */}
                    {viewAudio?.seconds == null && <span className="visually-hidden">。{speechNote}</span>}
                  </p>
                )}
                {view && viewAudio?.seconds != null && (
                  // この画面で聞く（自動では再生しない。読み上げと重なると聞き取れないため）。ダウンロードは上の「音声ファイル」
                  <section className="audio-player" aria-labelledby="audio-player-heading">
                    <h3 id="audio-player-heading" className="audio-player-heading">
                      音声ファイルの再生（第{view.number}版{viewAudio.missing ? "・途中まで" : ""}）
                    </h3>
                    <audio
                      controls
                      preload="metadata"
                      aria-labelledby="audio-player-heading"
                      src={audioUrl(doc.id, view.versionId, viewAudio.created_at)}
                    />
                  </section>
                )}
              </div>
            </div>

            {error?.where === "result" && <ErrorCard error={error} />}

            <fieldset className="view-settings">
              <legend>表示設定</legend>
              <div className="setting-item">
                <label className="check">
                  <input
                    type="checkbox"
                    checked={readingStyle === "symbols" || !!langForms.symbolsOnly}
                    disabled={!!langForms.symbolsOnly}
                    title={langForms.symbolsOnly ? `${langForms.label}は、記号で囲む形だけです` : undefined}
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
              <h3 ref={contentHeadingRef} tabIndex={-1}>
                内容（{viewLang ? `${langForms.label}・` : ""}
                {view ? `第${view.number}版` : "未作成"}）
              </h3>
              {view && contentNote && <p>{contentNote}</p>}
            </div>

            {/* まだない言語：作っているあいだの進み具合と、失敗したときのエラーだけを本文の場所に出す */}
            {!view && (translatingHere || error?.where === "translate") && translatePanel}

            {view && (
            <div className={`reading${panelTab ? " with-panel" : ""}${wide ? " large" : ""}`}>
              {/* 本文は 1 つの pre-wrap。区切りの行にだけ目印を付ける（前後のページへ移るボタンの行き先） */}
              {/* 翻訳は本文と区切りの行に lang 属性を付ける（スクリーンリーダーがその言語の声で読む）。
                  「〜を修正」のボタンは日本語のまま */}
              <div className="result-text" ref={textRef}>
                {blocks.map((b) => {
                  const name = pageName(b.page, hasMarkers);
                  const isEditing = editing?.page === b.page;
                  return (
                    <div key={b.page} className="page-block">
                      {b.marker !== null && (
                        <span
                          id={`page-${b.page}`}
                          data-page={b.page}
                          tabIndex={-1}
                          className="page-marker"
                          lang={htmlLang}
                        >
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
                            lang={htmlLang}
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
                            lang={htmlLang}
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
            )}
          </section>
        )}

        <JobsList
          jobs={jobs.filter(
            (j) => j.id !== jobId && j.id !== restJobId && j.id !== translateJob?.jobId && !(speechHere && j.id === speechJob?.jobId),
          )}
          finished={finishedJobs}
          onCancel={handleCancelJob}
          onResume={handleResumeJob}
          onFinish={handleFinishJob}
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
