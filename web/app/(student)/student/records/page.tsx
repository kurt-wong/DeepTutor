"use client";

// 学习记录页：只展示真实提交产生的 QCore 学习证据（Attempt/Error），
// 题目身份与答案/解析始终回 QCore 读取，不在 DT 侧复制题目内容。
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { ClipboardList, Loader2, RefreshCw } from "lucide-react";
import {
  fetchQcoreLearningRecords,
  type QcLearningRecordItem,
} from "@/lib/qcore-adapter/practice-provider";
import { fetchQuestionDetail, qidMap } from "@/lib/qcore-adapter/client";
import type { QCoreStudentQuestion } from "@/lib/qcore-adapter/types";
import { QCorePracticeView } from "@/components/qcore/QCorePracticeView";

type LoadedQuestion = {
  question: QCoreStudentQuestion;
  identity: (typeof qidMap)[string] | null;
};

const SOURCE_LABEL: Record<string, string> = {
  text: "文本作答",
  photo: "拍照作答",
  paper: "纸笔/答案提交",
  notebook: "旧题库",
};

function resultLabel(item: QcLearningRecordItem): { text: string; tone: string } {
  if (!item.graded) return { text: "待确认（未自动判分）", tone: "text-amber-600" };
  if (item.result === "correct") return { text: "正确", tone: "text-emerald-600" };
  if (item.result === "partial") return { text: "部分正确", tone: "text-amber-600" };
  return { text: "错误", tone: "text-destructive" };
}

export default function StudentRecordsPage() {
  const [items, setItems] = useState<QcLearningRecordItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [more, setMore] = useState(false);
  const [error, setError] = useState("");
  const [openId, setOpenId] = useState<string | null>(null);
  const [loaded, setLoaded] = useState<Record<string, LoadedQuestion | null>>({});
  const [questionError, setQuestionError] = useState("");

  async function load(reset: boolean) {
    const offset = reset ? 0 : items.length;
    if (reset) setLoading(true);
    else setMore(true);
    setError("");
    try {
      const body = await fetchQcoreLearningRecords(50, offset);
      setTotal(body.total);
      setItems(prev => (reset ? body.items : [...prev, ...body.items]));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
      setMore(false);
    }
  }

  useEffect(() => {
    void load(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const counts = useMemo(() => {
    const graded = items.filter(item => item.graded).length;
    const wrong = items.filter(item => item.result === "incorrect" || item.result === "partial").length;
    const pending = items.filter(item => !item.graded).length;
    return { graded, wrong, pending };
  }, [items]);

  async function toggle(item: QcLearningRecordItem) {
    if (openId === item.attempt_id) {
      setOpenId(null);
      return;
    }
    setOpenId(item.attempt_id);
    setQuestionError("");
    if (loaded[item.question_id] !== undefined) return;
    try {
      const detail = await fetchQuestionDetail(item.question_id);
      setLoaded(prev => ({
        ...prev,
        [item.question_id]: { question: detail.question, identity: qidMap[item.question_id] ?? null },
      }));
    } catch (err) {
      setLoaded(prev => ({ ...prev, [item.question_id]: null }));
      setQuestionError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <section className="mx-auto max-w-3xl">
      <div className="mb-4 flex items-center justify-between gap-3">
        <div>
          <h1 className="font-serif text-xl font-semibold">学习记录</h1>
          <p className="mt-1 text-xs text-muted-foreground">
            只包含真实提交产生的作答证据；题目与解析仍从 QCore 读取。
          </p>
        </div>
        <button
          type="button"
          onClick={() => void load(true)}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-lg border border-border px-3 py-1.5 text-xs disabled:opacity-50"
        >
          <RefreshCw size={13} />
          刷新
        </button>
      </div>

      {error && (
        <div role="alert" className="mb-4 rounded border border-destructive/30 p-3 text-sm text-destructive">
          {error}
        </div>
      )}

      <div className="mb-4 grid grid-cols-3 gap-2 text-center text-xs">
        <div className="rounded-xl border border-border p-3">
          <div className="text-lg font-semibold">{total}</div>
          <div className="text-muted-foreground">累计作答</div>
        </div>
        <div className="rounded-xl border border-border p-3">
          <div className="text-lg font-semibold text-destructive">{counts.wrong}</div>
          <div className="text-muted-foreground">错误/部分</div>
        </div>
        <div className="rounded-xl border border-border p-3">
          <div className="text-lg font-semibold text-amber-600">{counts.pending}</div>
          <div className="text-muted-foreground">待确认</div>
        </div>
      </div>

      {loading ? (
        <p role="status" className="flex items-center gap-2 py-8 text-sm text-muted-foreground">
          <Loader2 size={15} className="animate-spin" />
          加载学习记录…
        </p>
      ) : items.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-border p-8 text-center text-sm text-muted-foreground">
          <ClipboardList className="mx-auto mb-3" size={24} />
          <p>还没有真实作答记录。</p>
          <Link href="/student/practice" className="mt-3 inline-block underline">
            去练习 QCore 正式题目
          </Link>
        </div>
      ) : (
        <ul className="space-y-2">
          {items.map(item => {
            const identity = qidMap[item.question_id];
            const verdict = resultLabel(item);
            const isOpen = openId === item.attempt_id;
            const question = loaded[item.question_id];
            const photoName = item.image_path.split("/").pop() ?? "";
            return (
              <li key={item.attempt_id} className="rounded-xl border border-border bg-card">
                <button
                  type="button"
                  onClick={() => void toggle(item)}
                  className="flex w-full flex-wrap items-center justify-between gap-2 p-3 text-left text-sm hover:bg-muted/40"
                >
                  <span className="flex min-w-0 flex-wrap items-center gap-2">
                    <span className={`font-medium ${verdict.tone}`}>{verdict.text}</span>
                    <span className="text-xs text-muted-foreground">
                      {identity ? `${identity.subject} · ${identity.source_document_id}` : "未映射题目"}
                      {identity?.printed_number ? ` · 第${identity.printed_number}题` : ""}
                    </span>
                    <span className="rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">
                      {SOURCE_LABEL[item.source] ?? item.source}
                    </span>
                  </span>
                  <span className="text-xs text-muted-foreground">
                    {new Date(item.submitted_at * 1000).toLocaleString()}
                  </span>
                </button>

                {isOpen && (
                  <div className="space-y-3 border-t border-border p-3 text-sm">
                    <div>
                      <div className="text-xs font-medium text-muted-foreground">你的作答</div>
                      <p className="mt-1 whitespace-pre-wrap break-words">{item.answer || "（空）"}</p>
                    </div>
                    {item.feedback && (
                      <div>
                        <div className="text-xs font-medium text-muted-foreground">评估依据</div>
                        <p className="mt-1 break-words text-xs">{item.feedback}</p>
                      </div>
                    )}
                    {item.error_id && (
                      <p className="text-xs text-destructive">
                        已记入错题（{item.error_type || "deviation"}），可在复习中重做。
                      </p>
                    )}
                    {item.knowledge_point_id ? (
                      <p className="text-xs text-muted-foreground">
                        知识节点：{item.knowledge_point_id}
                      </p>
                    ) : (
                      <p className="text-xs text-muted-foreground">知识节点：未映射（待补齐）</p>
                    )}
                    {photoName && (
                      <a
                        href={`/api/question-notebook/practice/qcore/learning/answer-photos/${encodeURIComponent(photoName)}`}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-block text-xs underline"
                      >
                        查看提交照片
                      </a>
                    )}

                    <div className="border-t border-border pt-2">
                      <div className="mb-1 text-xs font-medium text-muted-foreground">
                        QCore 正式题目与解析
                      </div>
                      {questionError && !question && (
                        <p className="text-xs text-destructive">{questionError}</p>
                      )}
                      {question === undefined ? (
                        <p className="flex items-center gap-2 text-xs text-muted-foreground">
                          <Loader2 size={13} className="animate-spin" />
                          从 QCore 读取…
                        </p>
                      ) : question === null ? (
                        <p className="text-xs text-destructive">
                          题目当前不可读取（可能已撤销发布或 Revision 变化）。
                        </p>
                      ) : (
                        <QCorePracticeView
                          question={question.question}
                          identity={question.identity}
                          revealed
                          answer=""
                          onAnswer={() => {}}
                        />
                      )}
                    </div>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}

      {items.length < total && (
        <button
          type="button"
          onClick={() => void load(false)}
          disabled={more}
          className="mt-4 w-full rounded-xl border border-border py-2 text-sm disabled:opacity-50"
        >
          {more ? "加载中…" : "加载更多"}
        </button>
      )}
    </section>
  );
}
