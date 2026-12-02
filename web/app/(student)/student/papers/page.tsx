"use client";

import { useCallback, useEffect, useState } from "react";

interface Paper {
  id: string;
  title: string;
  subject: string;
  exam_type: string;
  year: number | null;
  region: string;
  paper_variant: string;
  source: string;
  visibility: string;
  sha256: string;
  page_count: number | null;
  created_at: string;
}

interface PaperResponse {
  papers?: Paper[];
  paper?: Paper;
  detail?: string;
}

export default function PaperLibraryPage() {
  const [papers, setPapers] = useState<Paper[]>([]);
  const [selected, setSelected] = useState<Paper | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [subject, setSubject] = useState("");
  const [examType, setExamType] = useState("");
  const [year, setYear] = useState("");
  const [uploading, setUploading] = useState(false);
  const [showUpload, setShowUpload] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams();
      if (subject.trim()) params.set("subject", subject.trim());
      if (examType.trim()) params.set("exam_type", examType.trim());
      if (year.trim()) params.set("year", year.trim());
      const response = await fetch(`/api/papers?${params.toString()}`, { cache: "no-store" });
      const data = (await response.json()) as PaperResponse;
      if (!response.ok) throw new Error(data.detail || `加载失败（${response.status}）`);
      setPapers(data.papers ?? []);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载失败");
    } finally {
      setLoading(false);
    }
  }, [subject, examType, year]);

  useEffect(() => {
    void load();
  }, [load]);

  const upload = async (file: File, form: HTMLFormElement) => {
    setUploading(true);
    setError("");
    try {
      const data = new FormData(form);
      data.set("file", file);
      const response = await fetch("/api/papers", { method: "POST", body: data });
      const payload = (await response.json()) as PaperResponse;
      if (!response.ok) throw new Error(payload.detail || `上传失败（${response.status}）`);
      if (payload.paper) setSelected(payload.paper);
      setShowUpload(false);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "上传失败");
    } finally {
      setUploading(false);
    }
  };

  return (
    <div className="flex h-full min-h-0 flex-col px-4 py-5 lg:px-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">题库 · 原始试卷</h1>
          <p className="mt-1 text-sm text-[var(--muted-foreground)]">
            这里管理 PDF 原卷，不是 QCore 结构化题目。可按学科、考试类型、年份筛选。
          </p>
        </div>
        <button
          type="button"
          onClick={() => setShowUpload((value) => !value)}
          className="rounded-lg bg-[var(--primary)] px-3 py-2 text-sm font-medium text-white"
        >
          导入 PDF 试卷
        </button>
      </div>

      {showUpload ? (
        <form
          className="mt-4 grid gap-3 rounded-xl border border-[var(--border)] bg-[var(--card)] p-4 md:grid-cols-2"
          onSubmit={(event) => {
            event.preventDefault();
            const form = event.currentTarget;
            const file = new FormData(form).get("file");
            if (file instanceof File && file.size > 0) void upload(file, form);
            else setError("请选择一个 PDF 文件");
          }}
        >
          <label className="text-sm">
            标题
            <input name="title" className="mt-1 w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2" />
          </label>
          <label className="text-sm">
            学科
            <input name="subject" placeholder="数学 / 物理 / 化学" className="mt-1 w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2" />
          </label>
          <label className="text-sm">
            考试类型
            <input name="exam_type" placeholder="高考 / 期中 / 期末 / 会考" className="mt-1 w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2" />
          </label>
          <label className="text-sm">
            年份
            <input name="year" type="number" placeholder="2025" className="mt-1 w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2" />
          </label>
          <label className="text-sm">
            地区
            <input name="region" placeholder="全国 / 江苏 / 北京" className="mt-1 w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2" />
          </label>
          <label className="text-sm">
            来源
            <input name="source" placeholder="来源说明（可选）" className="mt-1 w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2" />
          </label>
          <label className="text-sm md:col-span-2">
            PDF 文件
            <input name="file" type="file" accept="application/pdf,.pdf" className="mt-1 block w-full text-sm" />
          </label>
          <div className="flex gap-2 md:col-span-2">
            <button
              type="submit"
              disabled={uploading}
              className="rounded-lg bg-[var(--primary)] px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
            >
              {uploading ? "上传中…" : "上传到 MinIO"}
            </button>
            <button type="button" onClick={() => setShowUpload(false)} className="rounded-lg border border-[var(--border)] px-4 py-2 text-sm">
              取消
            </button>
          </div>
        </form>
      ) : null}

      <div className="mt-4 flex flex-wrap gap-2">
        <input
          value={subject}
          onChange={(event) => setSubject(event.target.value)}
          placeholder="学科"
          className="w-28 rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-1.5 text-sm"
        />
        <input
          value={examType}
          onChange={(event) => setExamType(event.target.value)}
          placeholder="考试类型"
          className="w-32 rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-1.5 text-sm"
        />
        <input
          value={year}
          onChange={(event) => setYear(event.target.value)}
          placeholder="年份"
          inputMode="numeric"
          className="w-24 rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-1.5 text-sm"
        />
        <button type="button" onClick={() => void load()} className="rounded-lg border border-[var(--border)] px-3 py-1.5 text-sm">
          刷新
        </button>
      </div>

      {error ? <p className="mt-3 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p> : null}

      <div className="mt-4 grid min-h-0 flex-1 gap-4 lg:grid-cols-[340px_1fr]">
        <div className="min-h-0 overflow-auto rounded-xl border border-[var(--border)] bg-[var(--card)]">
          {loading ? <p className="p-4 text-sm text-[var(--muted-foreground)]">加载中…</p> : null}
          {!loading && papers.length === 0 ? (
            <p className="p-4 text-sm text-[var(--muted-foreground)]">还没有 PDF 试卷。点击右上角导入。</p>
          ) : null}
          {papers.map((paper) => (
            <button
              key={paper.id}
              type="button"
              onClick={() => setSelected(paper)}
              className={`block w-full border-b border-[var(--border)] p-3 text-left last:border-b-0 ${
                selected?.id === paper.id ? "bg-[var(--primary)]/5" : "hover:bg-[var(--muted)]/40"
              }`}
            >
              <span className="block text-sm font-medium">{paper.title}</span>
              <span className="mt-1 block text-xs text-[var(--muted-foreground)]">
                {[paper.subject, paper.exam_type, paper.year, paper.region].filter(Boolean).join(" · ") || "未分类"}
              </span>
            </button>
          ))}
        </div>
        <div className="min-h-[420px] overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--card)]">
          {selected ? (
            <div className="flex h-full flex-col">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border)] p-3">
                <span className="text-sm font-medium">{selected.title}</span>
                <a
                  href={`/api/papers/${selected.id}/file`}
                  target="_blank"
                  rel="noreferrer"
                  className="rounded-lg border border-[var(--border)] px-2.5 py-1 text-xs"
                >
                  在新窗口打开 PDF
                </a>
              </div>
              <iframe
                title={selected.title}
                src={`/api/papers/${selected.id}/file`}
                className="min-h-[500px] flex-1 w-full"
              />
            </div>
          ) : (
            <p className="p-6 text-sm text-[var(--muted-foreground)]">选择左侧试卷预览 PDF。</p>
          )}
        </div>
      </div>
    </div>
  );
}
