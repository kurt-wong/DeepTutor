"use client";

// C1 阶段1 — QCore Practice 学生链路入口（正式发布集消费）。
// 题源唯一：:8811 Student API（经同源代理）；发布集每次进入即取即用。
// 筛选元数据（学科/卷/印刷号）来自 qid-map 辅助索引；**入队资格只由 API 发布集决定**。
import { useEffect, useMemo, useState } from "react";
import { PracticeSession } from "@/components/learning/practice/PracticeSession";
import {
  listQcorePracticeRefs,
} from "@/lib/qcore-adapter/practice-provider";
import { qidMap, QcNotFoundError, QcUnavailableError } from "@/lib/qcore-adapter/client";
import type { PracticeSourceRef } from "@/lib/practice-source";

type QueueItem = {
  kind: "qcore";
  questionId: string;
  revisionId: string;
  subject: string;
  paper: string;
  printedNumber: string | null;
};

export default function QCorePracticePage() {
  const [items, setItems] = useState<QueueItem[] | null>(null);
  const [error, setError] = useState("");
  const [started, setStarted] = useState(false);
  const [subjectFilter, setSubjectFilter] = useState<string>("");
  const [paperFilter, setPaperFilter] = useState<string>("");
  const [worksheetBusy, setWorksheetBusy] = useState(false);
  const [worksheetError, setWorksheetError] = useState("");
  const [sheetBusy, setSheetBusy] = useState(false);
  const [sheetError, setSheetError] = useState("");
  const [sheetResults, setSheetResults] = useState<Array<Record<string, unknown>> | null>(null);
  const [photoBusy, setPhotoBusy] = useState(false);
  const [photoError, setPhotoError] = useState("");
  const [photoResult, setPhotoResult] = useState<Record<string, unknown> | null>(null);
  const [mastery, setMastery] = useState<Record<string, unknown> | null>(null);
  const [recommendations, setRecommendations] = useState<Array<Record<string, unknown>>>([]);

  useEffect(() => {
    let active = true;
    listQcorePracticeRefs()
      .then((refs) => {
        if (!active) return;
        setItems(
          refs.map((r) => {
            const meta = qidMap[r.questionId];
            return {
              kind: "qcore" as const,
              questionId: r.questionId,
              revisionId: r.revisionId,
              subject: meta?.subject ?? "未映射",
              paper: meta?.source_document_id ?? "未映射",
              printedNumber: meta?.printed_number ?? null,
            };
          }),
        );
      })
      .catch((err) => {
        if (!active) return;
        if (err instanceof QcNotFoundError) {
          setError("发布集当前不可读取（未发布或不存在）。");
        } else if (err instanceof QcUnavailableError) {
          setError("Student API 暂不可达，请稍后重试。");
        } else {
          setError(String((err as Error).message || err));
        }
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    void (async () => {
      try {
        const [m, r] = await Promise.all([
          fetch("/api/question-notebook/practice/qcore/mastery/summary", { cache: "no-store" }),
          fetch("/api/question-notebook/practice/qcore/recommendations", { cache: "no-store" }),
        ]);
        if (active && m.ok) setMastery((await m.json()) as Record<string, unknown>);
        if (active && r.ok) {
          const body = (await r.json()) as { recommendations?: Array<Record<string, unknown>> };
          setRecommendations(body.recommendations ?? []);
        }
      } catch {
        // Learning summary is optional; the practice page still works without it.
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  const subjects = useMemo(
    () => Array.from(new Set((items ?? []).map((i) => i.subject))).sort(),
    [items],
  );
  const papers = useMemo(() => {
    const pool = (items ?? []).filter(
      (i) => !subjectFilter || i.subject === subjectFilter,
    );
    return Array.from(new Set(pool.map((i) => i.paper))).sort();
  }, [items, subjectFilter]);

  const filtered = useMemo(
    () =>
      (items ?? []).filter(
        (i) =>
          (!subjectFilter || i.subject === subjectFilter) &&
          (!paperFilter || i.paper === paperFilter),
      ),
    [items, subjectFilter, paperFilter],
  );

  const createWorksheet = async () => {
    setWorksheetBusy(true);
    setWorksheetError("");
    try {
      const response = await fetch("/api/question-notebook/practice/qcore/worksheets", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          question_ids: filtered.slice(0, 30).map((i) => i.questionId),
          title: `QCore 练习卷 · ${Math.min(30, filtered.length)} 题`,
        }),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(String(body?.detail ?? `HTTP ${response.status}`));
      window.open(body.download_url, "_blank", "noopener,noreferrer");
    } catch (err) {
      setWorksheetError(err instanceof Error ? err.message : String(err));
    } finally {
      setWorksheetBusy(false);
    }
  };

  const uploadSheet = async (file: File) => {
    setSheetBusy(true);
    setSheetError("");
    setSheetResults(null);
    try {
      const form = new FormData();
      form.append("file", file);
      const response = await fetch("/api/question-notebook/practice/qcore/paper/ocr-sheet", {
        method: "POST",
        body: form,
      });
      const body = await response.json();
      if (!response.ok) throw new Error(String(body?.detail ?? `HTTP ${response.status}`));
      setSheetResults((body.results as Array<Record<string, unknown>>) ?? []);
    } catch (err) {
      setSheetError(err instanceof Error ? err.message : String(err));
    } finally {
      setSheetBusy(false);
    }
  };

  const uploadQuestionPhoto = async (file: File) => {
    setPhotoBusy(true);
    setPhotoError("");
    setPhotoResult(null);
    try {
      const form = new FormData();
      form.append("file", file);
      const response = await fetch("/api/question-notebook/practice/qcore/photo/question", {
        method: "POST",
        body: form,
      });
      const body = await response.json();
      if (!response.ok) throw new Error(String(body?.detail ?? `HTTP ${response.status}`));
      setPhotoResult(body as Record<string, unknown>);
    } catch (err) {
      setPhotoError(err instanceof Error ? err.message : String(err));
    } finally {
      setPhotoBusy(false);
    }
  };

  return (
    <section className="mx-auto max-w-3xl">
      <div className="mb-4 border-l-2 border-border pl-3 text-xs text-muted-foreground">
        学生链路 · Question Core 唯一题源（:8811 Student API，图片 :8812 白名单）。
        不读旧题库；未发布题不可达。
      </div>
      {error && (
        <div role="alert" className="mb-4 rounded border border-destructive/30 p-3 text-sm text-destructive">
          {error}
        </div>
      )}
      {!items ? (
        <p role="status" className="py-8 text-sm text-muted-foreground">
          加载 Question Core 发布集…
        </p>
      ) : started ? (
        <PracticeSession
          sourceItems={filtered.map(({ kind, questionId, revisionId }) => ({
            kind,
            questionId,
            revisionId,
          }))}
          onClose={() => setStarted(false)}
          backLabel="返回 QCore 练习"
        />
      ) : (
        <div className="rounded-2xl border border-border bg-card p-6">
          <h1 className="font-serif text-xl font-semibold">QCore 真题练习</h1>
          <p className="mt-2 text-sm text-muted-foreground">
            当前发布集共 {items.length} 道（Student API 实时结果）。作答记录以
            question_id + revision_id 关联，题目内容零复制。
          </p>

          <div className="mt-4 space-y-2">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="text-muted-foreground">学科：</span>
              <button
                type="button"
                onClick={() => {
                  setSubjectFilter("");
                  setPaperFilter("");
                }}
                className={`rounded px-2 py-1 border ${!subjectFilter ? "border-primary bg-primary/10" : "border-border"}`}
              >
                全部
              </button>
              {subjects.map((s) => (
                <button
                  key={s}
                  type="button"
                  onClick={() => {
                    setSubjectFilter(s);
                    setPaperFilter("");
                  }}
                  className={`rounded px-2 py-1 border ${subjectFilter === s ? "border-primary bg-primary/10" : "border-border"}`}
                >
                  {s}
                </button>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="text-muted-foreground">试卷：</span>
              <button
                type="button"
                onClick={() => setPaperFilter("")}
                className={`rounded px-2 py-1 border ${!paperFilter ? "border-primary bg-primary/10" : "border-border"}`}
              >
                全部
              </button>
              {papers.map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => setPaperFilter(p)}
                  className={`rounded px-2 py-1 border ${paperFilter === p ? "border-primary bg-primary/10" : "border-border"}`}
                >
                  {p.replace(/（教师版）\(1\)$/, "")}
                </button>
              ))}
            </div>
            <p className="text-xs text-muted-foreground">
              待练习：{filtered.length} 道
              {filtered.length > 0 && (
                <>（{filtered.map((i) => `第${i.printedNumber ?? "?"}题`).join("、")}）</>
              )}
            </p>
          </div>

          <button
            type="button"
            disabled={filtered.length === 0}
            onClick={() => setStarted(true)}
            className="mt-4 rounded-xl bg-primary px-5 py-2.5 text-sm text-primary-foreground disabled:opacity-40"
          >
            开始练习
          </button>
          <button
            type="button"
            disabled={filtered.length === 0 || worksheetBusy}
            onClick={() => void createWorksheet()}
            className="mt-4 ml-3 rounded-xl border border-border px-5 py-2.5 text-sm disabled:opacity-40"
          >
            {worksheetBusy ? "生成中…" : "下载纸笔练习卷（前 30 题）"}
          </button>
          {worksheetError && <p className="mt-2 text-sm text-destructive">{worksheetError}</p>}
          <div className="mt-4 rounded-xl border border-dashed border-border p-3 text-sm">
            <div className="font-medium">上传整卷作答照片</div>
            <p className="mt-1 text-xs text-muted-foreground">
              PaddleOCR-VL-1.6 整页识别；按题号切块，匹配 QCore 后逐题评分。
            </p>
            <input
              type="file"
              accept="image/*"
              disabled={sheetBusy}
              className="mt-2 text-xs"
              onChange={(event) => {
                const file = event.target.files?.[0];
                if (file) void uploadSheet(file);
              }}
            />
            {sheetBusy && <p className="mt-2 text-xs">识别与评分中（PaddleOCR 可能需要数十秒）…</p>}
            {sheetError && <p className="mt-2 text-xs text-destructive">{sheetError}</p>}
            {sheetResults && (
              <div className="mt-2 space-y-1 text-xs">
                {sheetResults.map((item, index) => (
                  <div key={index} className="rounded border px-2 py-1">
                    第 {String(item.number ?? index + 1)} 题：
                    {String(item.status ?? "needs_review")}
                    {item.answer ? ` · 答案 ${String(item.answer)}` : ""}
                    {item.wrote ? " · 已写入学习证据" : " · 未写入"}
                  </div>
                ))}
              </div>
            )}
          </div>
          <div className="mt-4 rounded-xl border border-dashed border-border p-3 text-sm">
            <div className="font-medium">上传题目照片（识题 / 讲解）</div>
            <p className="mt-1 text-xs text-muted-foreground">
              只识别题目，不自动写入作答或错题；匹配不到时进入 Unknown Session。
            </p>
            <input
              type="file"
              accept="image/*"
              disabled={photoBusy}
              className="mt-2 text-xs"
              onChange={(event) => {
                const file = event.target.files?.[0];
                if (file) void uploadQuestionPhoto(file);
              }}
            />
            {photoBusy && <p className="mt-2 text-xs">识别与匹配中…</p>}
            {photoError && <p className="mt-2 text-xs text-destructive">{photoError}</p>}
            {photoResult && (
              <div className="mt-2 space-y-1 text-xs">
                <p>
                  {photoResult.matched
                    ? "已匹配 QCore 正式题目，可查看答案与详解。"
                    : "未唯一匹配，已保留候选与 Unknown Session，不会记错题。"}
                </p>
                {Array.isArray(photoResult.candidates) && photoResult.candidates.length > 0 && (
                  <p className="text-muted-foreground">
                    候选：{photoResult.candidates.length} 个；最高分{" "}
                    {String(
                      (photoResult.candidates[0] as Record<string, unknown>)?.score ?? "n/a",
                    )}
                  </p>
                )}
                {photoResult.unknown_session_id ? (
                  <p className="text-muted-foreground">
                    Unknown Session：{String(photoResult.unknown_session_id)}
                  </p>
                ) : null}
                {photoResult.question ? (
                  <details className="rounded border p-2">
                    <summary className="cursor-pointer">查看匹配题目与教学事实</summary>
                    <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words text-[11px]">
                      {JSON.stringify(photoResult.question, null, 2)}
                    </pre>
                  </details>
                ) : null}
              </div>
            )}
          </div>
          {(mastery || recommendations.length > 0) && (
            <div className="mt-4 rounded-xl border border-border p-3 text-sm">
              <div className="font-medium">学习掌握度与推荐</div>
              <p className="mt-1 text-xs text-muted-foreground">
                仅消费真实作答证据；候选知识映射不作为严格路径门禁。
              </p>
              {mastery ? (
                <p className="mt-2 text-xs">
                  证据数 {String(mastery.total_evidence ?? 0)} · 未映射{" "}
                  {String(mastery.unmapped_evidence ?? 0)}
                </p>
              ) : null}
              {recommendations.length > 0 ? (
                <p className="mt-1 text-xs text-muted-foreground">
                  推荐复习题：{recommendations.map((r) => String(r.question_id).slice(0, 8)).join("、")}
                </p>
              ) : (
                <p className="mt-1 text-xs text-muted-foreground">暂无足够证据生成推荐。</p>
              )}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
