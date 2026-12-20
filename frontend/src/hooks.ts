import { useEffect, useState } from "react";
import { estimateFile, getProgress, newJobId, type Estimate, type Progress } from "./api";
import { suffixOf } from "./format";

export const IMAGE_SUFFIXES = [".png", ".jpg", ".jpeg"];
export const PAGED_SUFFIXES = [".pdf", ".docx", ".pptx"];

export type Thumbnail =
  | { state: "loading" }
  | { state: "ready"; url: string; pages?: number }
  | { state: "none"; pages?: number }; // Excel・HTML などページのない形式、または作れなかったとき

/** 選んだファイルのサムネイル。画像はそのまま、PDF・Word・PowerPoint はサーバーで 1 ページ目を画像にする。 */
export function useThumbnail(file: File | null): Thumbnail {
  const [thumb, setThumb] = useState<Thumbnail>({ state: "none" });
  useEffect(() => {
    if (!file) {
      setThumb({ state: "none" });
      return;
    }
    let url = "";
    let cancelled = false;
    const suffix = suffixOf(file.name);
    if (IMAGE_SUFFIXES.includes(suffix)) {
      url = URL.createObjectURL(file);
      setThumb({ state: "ready", url, pages: 1 });
    } else if (PAGED_SUFFIXES.includes(suffix)) {
      setThumb({ state: "loading" });
      const body = new FormData();
      body.append("file", file);
      fetch("/api/thumbnail", { method: "POST", body })
        .then(async (res) => {
          if (cancelled) return;
          if (res.status !== 200) return setThumb({ state: "none" });
          const pages = Number(res.headers.get("X-Page-Count")) || undefined;
          url = URL.createObjectURL(await res.blob());
          if (cancelled) URL.revokeObjectURL(url);
          else setThumb({ state: "ready", url, pages });
        })
        .catch(() => !cancelled && setThumb({ state: "none" }));
    } else {
      setThumb({ state: "none" });
    }
    return () => {
      cancelled = true;
      if (url) URL.revokeObjectURL(url);
    };
  }, [file]);
  return thumb;
}

/** 変換中の経過秒数。読み上げ領域には入れない（毎秒読み上げられてしまうため）。 */
export function useElapsed(running: boolean) {
  const [elapsed, setElapsed] = useState(0);
  useEffect(() => {
    if (!running) return;
    setElapsed(0);
    const started = Date.now();
    const id = setInterval(() => setElapsed(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => clearInterval(id);
  }, [running]);
  return elapsed;
}

export type Theme = "light" | "dark";

/** 配色。既定は明るい表示で、見出しの横の月のボタンで暗い表示に切り替える。選択はブラウザに保存する。 */
export function useTheme() {
  const [theme, setTheme] = useState<Theme>(() => (localStorage.getItem("theme") === "dark" ? "dark" : "light"));
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    if (theme === "dark") localStorage.setItem("theme", "dark");
    else localStorage.removeItem("theme");
  }, [theme]);
  return [theme, setTheme] as const;
}

export type EstimateState =
  | { state: "idle" }
  | { state: "loading"; progress: Progress | null; elapsed: number }
  | { state: "ready"; estimate: Estimate }
  | { state: "error" };

/** 選んだファイルの費用の見積もり。文字のないページは OCR をかけるので数秒〜十数秒かかる。
 * 見積もり中は、いまの工程と何ページ目かを問い合わせて返す */
export function useEstimate(file: File | null): EstimateState {
  const [state, setState] = useState<{ state: "idle" | "loading" | "error" } | { state: "ready"; estimate: Estimate }>({
    state: "idle",
  });
  const [jobId, setJobId] = useState<string | null>(null);
  const progress = useProgress(jobId);
  const elapsed = useElapsed(state.state === "loading");
  useEffect(() => {
    if (!file) {
      setState({ state: "idle" });
      return;
    }
    const controller = new AbortController();
    const id = newJobId();
    setJobId(id);
    setState({ state: "loading" });
    estimateFile(file, id, controller.signal)
      .then((estimate) => setState({ state: "ready", estimate }))
      .catch(() => !controller.signal.aborted && setState({ state: "error" }))
      .finally(() => !controller.signal.aborted && setJobId(null));
    return () => controller.abort();
  }, [file]);
  return state.state === "loading" ? { state: "loading", progress, elapsed } : (state as EstimateState);
}

/** 変換中の進み具合を 1 秒ごとに問い合わせる */
export function useProgress(jobId: string | null): Progress | null {
  const [progress, setProgress] = useState<Progress | null>(null);
  useEffect(() => {
    setProgress(null);
    if (!jobId) return;
    let stopped = false;
    const poll = () =>
      getProgress(jobId)
        .then((p) => !stopped && setProgress(p))
        .catch(() => {}); // 始まる前・終わった後は 404 になる
    poll();
    const id = setInterval(poll, 1000);
    return () => {
      stopped = true;
      clearInterval(id);
    };
  }, [jobId]);
  return progress;
}
