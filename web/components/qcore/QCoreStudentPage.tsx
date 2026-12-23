"use client";

// QCORE-DEEPTUTOR-STUDENT-INTEGRATION-01 — Student 页面（只读汇总）。
// 只展示 Question Core 已发布题目的科目/年级/考试类型/试题类型汇总；
// 不在此处逐题列出。需要核对单题时用 ?q=<questionId> 直接打开详情。
import { useCallback, useEffect, useRef, useState } from "react";
import { QuestionContent } from "@/components/qcore/QCoreBlocks";
import { fetchQuestionDetail } from "@/lib/qcore-adapter/client";
import qcoreSummaryJson from "@/lib/qcore-adapter/qcore-summary-current.json";
import type {
  QCoreMappingReport,
  QCoreStudentQuestion,
} from "@/lib/qcore-adapter/types";

type QCoreSummary = {
  generated_from: string;
  generated_at: string;
  total: number;
  by_subject: Record<string, number>;
  by_grade: Record<string, number>;
  by_exam_type: Record<string, number>;
  by_question_type: Record<string, number>;
};

const qcoreSummary = qcoreSummaryJson as QCoreSummary;

const QUESTION_TYPE_LABELS: Record<string, string> = {
  single_choice: "单选题",
  multi_choice: "多选题",
  fill_blank: "填空题",
  short_answer: "简答题",
  essay: "作文/解答题",
  reading: "阅读题",
  cloze: "完形填空",
  grammar_fill: "语法填空",
  seven_to_five: "七选五",
};

function questionTypeLabel(type: string): string {
  return QUESTION_TYPE_LABELS[type] ?? type;
}

function QuestionDetail({ question }: { question: QCoreStudentQuestion }) {
  // 统一版式（Owner 2026-11-24）：材料 / 小问题干 / 选项一律走
  // QuestionContent，按源行号统一排版（七选五的 A–G 因此落在短文之后）；
  // 不再有「灰色卡片 / 裸行」两套样式，也不再有 materials-first / bodies 两段。
  return (
    <div className="mt-4">
      <QuestionContent
        materials={question.content.materials}
        bodies={question.content.bodies}
      />
      <div className="mt-3 text-xs border-t pt-2 text-gray-600">
        答案：{question.answerVisible ? "（按策略可见）" : question.answersNote ?? "按可见性策略隐藏"} · 解析：
        {question.explanationVisible ? "（按策略可见）" : question.explanationNote ?? "按可见性策略隐藏"}
      </div>
    </div>
  );
}

function SummaryTable({ title, rows }: { title: string; rows: [string, number][] }) {
  return (
    <div className="rounded border p-3">
      <div className="text-sm font-medium mb-2">{title}</div>
      <table className="w-full text-xs">
        <tbody>
          {rows.map(([name, count]) => (
            <tr key={name} className="border-b last:border-b-0">
              <td className="py-1 pr-2">{name}</td>
              <td className="py-1 text-right font-mono">{count.toLocaleString("zh-CN")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function QCoreStudentPage() {
  const [error, setError] = useState<string | null>(null);
  const [detail, setDetail] = useState<{ question: QCoreStudentQuestion; report: QCoreMappingReport } | null>(null);
  const [loadingId, setLoadingId] = useState<string | null>(null);
  // PBA：?api=<base> 源切换（验收隔离通道用）；缺省=正式同源代理，行为不变。
  const [apiBase] = useState<string | undefined>(() => {
    if (typeof window === "undefined") return undefined;
    return new URLSearchParams(window.location.search).get("api") || undefined;
  });

  // PBA 验收：允许 ?q=<questionId> 直接打开隔离库中的真实 Question。
  const [initialQuestionId] = useState<string | null>(() => {
    if (typeof window === "undefined") return null;
    return new URLSearchParams(window.location.search).get("q");
  });

  const detailRef = useRef<HTMLDivElement | null>(null);

  const open = useCallback(async (id: string) => {
    setLoadingId(id);
    try {
      setDetail(await fetchQuestionDetail(id, { apiBase }));
      setError(null);
      // 详情渲染在汇总上方，打开后滚回可视区
      requestAnimationFrame(() => {
        detailRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    } catch (e) {
      setError(String(e));
    } finally {
      setLoadingId(null);
    }
  }, [apiBase]);

  useEffect(() => {
    if (initialQuestionId) {
      void open(initialQuestionId);
    }
  }, [initialQuestionId, open]);

  return (
    <div className="h-full w-full overflow-y-auto">
      <div className="max-w-3xl mx-auto p-4">
      {apiBase && (
        <div className="mb-2 border-l-2 border-border pl-2 text-xs text-muted-foreground">
          验收候选环境（隔离数据源）：{apiBase} — 非正式题库，验收用途。
        </div>
      )}
      <h1 className="text-lg font-semibold mb-1">Question Core · 学生题目（只读）</h1>
      <p className="text-xs text-gray-500 mb-3">
        {apiBase
          ? "汇总为正式 QCore 已发布题目快照；单题详情走隔离验收候选读取通道，答案/解析按可见性保护，经逐题预览核对。"
          : "数据源：Question Core Student API（已审核发布内容）；此处仅展示汇总，年级/考试类型按来源文档元数据统计，未识别标为「未标注」。"}
      </p>
      <a
        href="/learning/qcore/teach"
        className="mb-3 inline-flex items-center rounded border px-3 py-1.5 text-xs hover:bg-muted"
      >
        拍照讲题（OCR → QCore 匹配 → Interactive Lesson）
      </a>
      {error && <div className="text-sm text-red-600 border border-red-300 rounded p-2 mb-2">{error}</div>}
      <div className="text-sm text-gray-700 mb-1">
        可消费题目：{qcoreSummary.total.toLocaleString("zh-CN")}
        <span className="text-xs text-gray-400 ml-2">（统计快照 {qcoreSummary.generated_at}）</span>
      </div>
      {detail && (
        <div ref={detailRef} className="mb-4">
          <div className="flex items-center justify-between mb-1">
            <span className="text-xs text-gray-500">
              题目详情{loadingId ? "（加载中…）" : ""}
            </span>
            <button
              type="button"
              onClick={() => setDetail(null)}
              className="text-xs text-gray-500 hover:text-gray-800 border rounded px-2 py-0.5"
            >
              关闭详情
            </button>
          </div>
          <QuestionDetail question={detail.question} />
        </div>
      )}
      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        <SummaryTable title="科目" rows={Object.entries(qcoreSummary.by_subject)} />
        <SummaryTable title="年级" rows={Object.entries(qcoreSummary.by_grade)} />
        <SummaryTable title="考试类型" rows={Object.entries(qcoreSummary.by_exam_type)} />
        <SummaryTable
          title="试题类型"
          rows={Object.entries(qcoreSummary.by_question_type).map(([type, count]) => [
            questionTypeLabel(type),
            count,
          ])}
        />
      </div>
      </div>
    </div>
  );
}
