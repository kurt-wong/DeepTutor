"""DeepTutor P4.1 Chat Orchestrator and deterministic Intent Router.

The orchestrator is a thin coordinator.  It does not store facts and does not
generate answers; it selects existing modules and assembles citable evidence
for the existing agent loop.

Modules:
  * qcore_question  -- QCore Student API (published only)
  * unified_retrieval -- Knowledge Intelligence Retrieval API
  * learning_record -- DeepTutor chat_history.db (read-only)
  * general_llm     -- no evidence, existing chat loop
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

RETRIEVAL_URL = os.environ.get("AITUTORS_RETRIEVAL_URL", "http://127.0.0.1:8810/retrieve")
QCORE_URL = os.environ.get("QCORE_STUDENT_API_URL", "http://127.0.0.1:8801")
FLAG = "DEEPTUTOR_P41_ORCHESTRATOR"
SOURCE_KEYS = ("qcore_question", "teaching_material", "knowledge_node", "learning_record", "ai_generated")


@dataclass
class Route:
    intent: str
    modules: list[str]
    reason: str
    confidence: float
    subject: str | None = None


@dataclass
class ModuleResult:
    module: str
    status: str
    sources: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    answer_mode: str = "grounded"


@dataclass
class Orchestration:
    route: Route
    module_results: list[ModuleResult]
    evidence_context: str
    sources: list[dict[str, Any]]
    answer_mode: str
    warnings: list[str]
    active_context: dict[str, Any]
    expansion_sources: list[dict[str, Any]] = field(default_factory=list)
    expansion_context: str = ""


# -- deterministic router -------------------------------------------------

KNOWLEDGE_WORDS = ("什么是", "是什么", "解释", "讲解", "知识点", "定义", "规律", "原理",
                   "怎么理解", "归纳", "总结", "区别", "有哪些", "系统讲",
                   "怎么判断", "如何判断", "判断方法", "的特点", "有什么特点",
                   "展示了什么", "包含什么", "内容是什么", "如何应用")
QUESTION_WORDS = ("这道题", "题目", "求解", "解答", "答案是", "选什么", "计算", "证明",
                  "已知", "求", "下列", "选择题", "填空题", "数学题", "物理题", "化学题",
                  "找一道", "找几道")
LEARNING_WORDS = ("我的错题", "我最近", "我掌握", "我的学习", "错题", "薄弱", "学习情况",
                  "复习建议", "我做过", "我没有做对", "我的成绩", "做错", "掌握得", "个人学习",
                  "复习什么", "需要复习", "没有做对", "学习计划")
COMPOSITE_WORDS = ("并且", "同时", "结合", "以及", "还需要", "考查哪些", "复习什么")
SUBJECT_WORDS = ("数学", "物理", "化学", "生物", "语文", "英语", "历史", "地理", "政治")
DOMAIN_TERMS: dict[str, tuple[str, ...]] = {
    "数学": ("函数", "数列", "抛物线", "椭圆", "双曲线", "导数", "几何", "方程", "不等式", "概率"),
    "物理": ("电场", "磁场", "电磁感应", "牛顿", "电路", "电阻", "力学", "光学", "热学", "加速度",
             "安培力", "洛伦兹力", "回旋加速器", "磁感应强度", "带电粒子", "匀强磁场",
             "磁感线", "磁通量", "左手定则", "右手定则", "安培定则", "电动势",
             "折射", "全反射", "干涉", "衍射", "偏振", "热力学", "理想气体", "内能",
             "简谐", "机械波", "波长", "振幅", "回复力", "单摆", "受迫振动",
             "分子动理论", "气体状态方程", "核反应", "衰变", "半衰期", "光电效应"),
    "化学": ("氧化", "还原", "离子", "胶体", "电解质", "元素", "化合物", "化学键", "反应", "溶液",
             "同素异形体", "分散系", "物质分类", "氧化物", "离子反应", "离子方程式",
             "原电池", "电解", "电极", "腐蚀", "燃料电池", "离子交换膜"),
    "生物": ("细胞", "酶", "遗传", "基因", "光合", "光合作用", "光反应", "暗反应",
             "细胞呼吸", "呼吸", "生态", "生态系统", "蛋白质", "蛋白质合成", "伴性",
             "伴性遗传", "遗传病", "染色体", "染色体变异", "性别决定", "减数分裂",
             "有丝分裂", "细胞膜", "细胞核", "细胞器", "线粒体", "叶绿体", "基因表达",
             "基因突变", "免疫", "免疫调节", "神经调节", "体液调节", "内环境", "稳态",
             "种群", "群落", "能量流动", "物质循环", "ATP", "DNA", "RNA", "转录"),
    "语文": ("文言", "阅读", "作文", "诗歌", "修辞", "病句"),
    "英语": ("完形", "语法", "阅读", "写作", "单词", "时态", "语态",
             "从句", "定语从句", "名词性从句", "状语从句", "宾语从句", "表语从句",
             "非谓语", "非谓语动词", "虚拟语气", "主谓一致", "被动语态",
             "现在完成时", "一般过去时", "一般现在时", "将来时", "情态动词",
             "介词", "冠词", "倒装", "强调句", "短语", "搭配",
             "阅读理解", "完形填空",
             "grammar", "tense", "clause", "relative clause", "subjunctive",
             "passive voice", "preposition", "vocabulary", "non-finite"),
    "历史": ("秦朝", "朝代", "革命", "战争", "改革开放", "历史"),
    "地理": ("气候", "地形", "洋流", "地质", "人口", "城市",
             "等高线", "比例尺", "剖面图", "经纬网", "等值线"),
    "政治": ("经济", "哲学", "政治", "法律", "文化", "人民代表大会",
             "新民主主义", "中国特色社会主义", "民主", "法治", "依法治国",
             "国家机构", "民族区域自治", "基层群众自治", "中国共产党"),
}

# Only a genuinely referential follow-up may inherit the previous turn's
# subject.  A question that stands on its own (even in the same session) must
# re-establish its own subject instead of borrowing the last one.
REFERENTIAL_MARKERS = ("这个", "这道", "该", "它", "上述", "刚才", "上一题",
                       "上面", "此", "这一步", "第二步", "该方法", "这种方法")



def _has(text: str, words: tuple[str, ...]) -> bool:
    return any(w in text for w in words)


def _is_referential(text: str) -> bool:
    return any(marker in text for marker in REFERENTIAL_MARKERS)


def _infer_subject_detail(text: str, history: list[dict[str, Any]]) -> tuple[str | None, bool]:
    """Return (subject, from_domain_term).

    ``from_domain_term`` is True when the current question itself names a
    subject-specific concept (函数/定语从句/人民代表大会…).  That is strong
    evidence the turn is a knowledge request even without a "是什么" cue.
    """
    scores: dict[str, int] = {}
    best_len: dict[str, int] = {}
    from_domain = False
    lowered = text.lower()
    for s in SUBJECT_WORDS:
        if s in text:
            scores[s] = scores.get(s, 0) + 10
            best_len[s] = max(best_len.get(s, 0), len(s))
    for s, terms in DOMAIN_TERMS.items():
        for term in terms:
            if term in text or (term.isascii() and term in lowered):
                scores[s] = scores.get(s, 0) + len(term)
                best_len[s] = max(best_len.get(s, 0), len(term))
                from_domain = True
    if scores:
        # Longer, more specific domain terms win ties: "光合作用"(4) beats
        # the generic 化学 term "反应"(2) in a biology question.
        return max(scores, key=lambda s: (scores[s], best_len.get(s, 0), -len(s))), from_domain
    if not _is_referential(text):
        return None, False
    for item in reversed(history or []):
        if item.get("role") != "user":
            continue
        content = item.get("content")
        if not isinstance(content, str):
            continue
        for s in SUBJECT_WORDS:
            if s in content:
                return s, True
        for s, terms in DOMAIN_TERMS.items():
            if _has(content, terms):
                return s, True
    return None, False


def infer_subject(text: str, history: list[dict[str, Any]]) -> str | None:
    """Current-question subject first; history only for a real follow-up.

    The previous implementation fell back to the last subject word found
    anywhere in the history.  That made "历史 then 政治" questions inherit
    ``历史`` and retrieve history sources for a politics question.  The
    fallback is now gated on an explicit referential marker and reads only the
    most recent *user* turn.
    """
    return _infer_subject_detail(text, history)[0]


def route(query: str, history: list[dict[str, Any]] | None = None,
          attachments: list[Any] | None = None) -> Route:
    history = history or []
    text = (query or "").strip()
    subject, from_domain = _infer_subject_detail(text, history)
    lowered = text.lower()
    attachment_text = ""
    for a in attachments or []:
        attachment_text += " " + str(getattr(a, "extracted_text", "") or "")
        attachment_text += " " + str(getattr(a, "filename", "") or "")
    all_text = text + " " + attachment_text

    question = _has(all_text, QUESTION_WORDS) or bool(attachment_text.strip())
    # A subject-specific concept named by the current question is itself a
    # knowledge request (e.g. "三角函数诱导公式"); a bare subject word alone
    # ("我喜欢物理") is not.  A referential follow-up that resolves to a subject
    # is a knowledge request as well, so it keeps the prior topic without
    # borrowing the prior *sources*.
    referential = _is_referential(text)
    knowledge = (
        _has(all_text, KNOWLEDGE_WORDS)
        or from_domain
        or (referential and subject is not None)
    ) and (
        subject is not None or "知识点" in all_text or "知识体系" in all_text
    )
    learning = _has(all_text, LEARNING_WORDS)
    composite = _has(all_text, COMPOSITE_WORDS) and (question or knowledge or learning)
    # A continuation that refers to a prior question inherits question mode.
    continuation = _has(text, ("刚才那道题", "这道题", "上一题", "这个方法能", "继续讲"))
    if continuation and not question:
        for item in reversed(history):
            content = str(item.get("content") or "")
            if item.get("role") == "user" and ("题" in content or _has(content, QUESTION_WORDS)):
                question = True
                break

    if composite:
        modules = []
        if question:
            modules.append("qcore_question")
        if knowledge or question:
            modules.append("unified_retrieval")
        if learning:
            modules.append("learning_record")
        return Route("composite", modules, "multiple business needs", 0.85, subject)
    if learning:
        return Route("learning_query", ["learning_record"], "personal learning query", 0.95, subject)
    if question:
        return Route("question_solve",
                     ["qcore_question", "unified_retrieval"],
                     "question/solve request", 0.9, subject)
    if knowledge:
        return Route("knowledge_query", ["unified_retrieval"], "subject knowledge request", 0.85, subject)
    if lowered in {"你好", "hi", "hello", "在吗", "谢谢", "好的"}:
        return Route("general_chat", ["general_llm"], "greeting", 0.99, subject)
    return Route("general_chat", ["general_llm"], "no business trigger", 0.7, subject)


# -- module clients -------------------------------------------------------

def _post(url: str, body: dict, timeout: int = 20) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _get(url: str, timeout: int = 15) -> dict:
    req = urllib.request.Request(url, headers={"X-QCore-Teaching-Content": "true"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _retrieval(query: str, subject: str | None, types: tuple[str, ...],
               top_k: int = 5) -> ModuleResult:
    try:
        data = _post(RETRIEVAL_URL, {
            "query": query,
            "subject": subject,
            "source_types": list(types),
            "top_k": top_k,
            "allow_auxiliary": False,
        })
        chunks = data.get("chunks") or []
        sources = []
        for c in chunks:
            sources.append({
                "type": c["source_type"],
                "id": c["source_id"],
                "revision": c.get("source_revision"),
                "evidence_refs": c.get("evidence_refs"),
                "eligible": c.get("eligible_for_generation"),
                "metadata": c.get("metadata"),
            })
        return ModuleResult(
            "unified_retrieval", "success" if chunks else "empty",
            sources=sources, evidence=chunks,
            warnings=[] if chunks else ["no retrieval hit"],
        )
    except Exception as exc:  # noqa: BLE001
        return ModuleResult("unified_retrieval", "error", warnings=[f"retrieval unavailable: {exc}"])


def _qcore(query: str, subject: str | None) -> ModuleResult:
    # The derived index is used only to find a candidate id; the official
    # Question/Answer payload is fetched from the Student API below.
    try:
        r = _retrieval(query, subject, ("qcore_question",), top_k=3)
        if not r.evidence:
            return ModuleResult("qcore_question", "not_found", warnings=["No published QCore match"],
                                answer_mode="ai_generated")
        best = r.evidence[0]
        qid = best["source_id"]
        detail = _get(f"{QCORE_URL}/student/questions/{qid}")
        if not detail or detail.get("question_id") != qid:
            return ModuleResult("qcore_question", "not_found", warnings=["QCore detail unavailable"],
                                answer_mode="ai_generated")
        return ModuleResult(
            "qcore_question", "found",
            sources=[{"type": "qcore_question", "id": qid,
                      "revision": detail.get("revision_id"),
                      "evidence_refs": [{"kind": "qcore_question", "question_id": qid}],
                      "eligible": True, "metadata": {"subject": detail.get("subject")}}],
            evidence=[{"content": json.dumps(detail, ensure_ascii=False),
                       "source_type": "qcore_question", "source_id": qid,
                       "source_revision": detail.get("revision_id")}],
            metadata={"match_score": best.get("relevance_score")},
        )
    except Exception as exc:  # noqa: BLE001
        return ModuleResult("qcore_question", "error", warnings=[f"QCore unavailable: {exc}"],
                            answer_mode="ai_generated")


def _learning_db_path() -> Path:
    home = Path(os.environ.get("DEEPTUTOR_HOME", str(Path(__file__).resolve().parents[2])))
    # tests and explicit env may point to a specific DB
    explicit = os.environ.get("DEEPTUTOR_LEARNING_DB")
    if explicit:
        return Path(explicit)
    return home / "data" / "user" / "chat_history.db"


def learning_counts() -> dict[str, int]:
    p = _learning_db_path()
    if not p.is_file():
        return {"attempts": 0, "evidence": 0, "errors": 0, "path_missing": 1}
    c = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    try:
        tabs = {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
        def count(t: str) -> int:
            return c.execute(f"select count(*) from {t}").fetchone()[0] if t in tabs else 0
        return {
            "attempts": count("qc_quiz_attempts") or count("assessment_attempts"),
            "evidence": count("qc_learning_evidence"),
            "errors": count("qc_error_records"),
            "db": str(p),
        }
    finally:
        c.close()


def _learning(query: str) -> ModuleResult:
    counts = learning_counts()
    if not counts.get("attempts"):
        return ModuleResult(
            "learning_record", "empty",
            sources=[], evidence=[],
            warnings=["no learning records available"],
            metadata=counts, answer_mode="no_personal_data",
        )
    # Read-only personal summary; this task deliberately does not expand the
    # learning schema or write path.
    p = _learning_db_path()
    c = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    try:
        tabs = {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
        rows = []
        if "qc_error_records" in tabs:
            rows = c.execute("select * from qc_error_records limit 5").fetchall()
        elif "practice_review_events" in tabs:
            rows = c.execute("select * from practice_review_events limit 5").fetchall()
        text = "个人学习记录摘要：" + json.dumps(counts, ensure_ascii=False) + "\n" + json.dumps(rows, ensure_ascii=False)
    finally:
        c.close()
    return ModuleResult(
        "learning_record", "success",
        sources=[{"type": "learning_record", "id": "chat_history.db",
                  "revision": None, "evidence_refs": [], "eligible": True,
                  "metadata": counts}],
        evidence=[{"content": text, "source_type": "learning_record",
                   "source_id": "chat_history.db", "source_revision": None}],
        metadata=counts,
    )


def _norm_text(text: str) -> str:
    return re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", "", text or "").lower()


def _query_terms(query: str) -> list[str]:
    out: list[str] = []
    for run in re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,}", query or ""):
        for i in range(len(run) - 1):
            t = run[i:i + 2]
            if t not in out:
                out.append(t)
    return out


def _coverage(query: str, text: str) -> float:
    terms = _query_terms(query)
    if not terms:
        return 0.0
    body = _norm_text(text)
    return sum(1 for t in terms if t in body) / len(terms)


GENERIC_PHRASES = {"基本内容", "主要内容", "是什么", "什么是", "如何判断", "怎么理解",
                   "我国人民", "有哪些", "会制度"}


def _topic_phrases(query: str, n: int = 4) -> list[str]:
    """Content-bearing n-grams only; generic question glue must not support a hit."""
    out: list[str] = []
    for run in re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,}", query or ""):
        for i in range(len(run) - n + 1):
            g = run[i:i + n]
            if g in GENERIC_PHRASES:
                continue
            if "的" in g:
                continue
            if any(w in g for w in ("什么", "基本", "内容", "如何", "怎么", "哪些", "我国")):
                continue
            if g not in out:
                out.append(g)
    return out


def _has_topic_phrase(query: str, text: str, n: int = 4) -> bool:
    body = _norm_text(text)
    return any(g in body for g in _topic_phrases(query, n))


def _has_long_phrase(query: str, text: str) -> bool:
    body = _norm_text(text)
    return any(g in body for g in _topic_phrases(query, 5))


def _split_evidence(query: str, modules: list[ModuleResult], sources: list[dict[str, Any]],
                    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    """Separate answer-supporting evidence from E1 related-expansion material.

    Support: a teaching/knowledge hit that contains a topic phrase from the
    current question: a 5-gram with coverage >= 0.30, or a 4-gram with
    coverage >= 0.35, or coverage >= 0.70.
    Expansion: same-subject hits with some lexical overlap but no such support.
    Other source types (QCore/learning record) always count as support.
    """
    texts: dict[tuple[str, str], str] = {}
    for m in modules:
        for ev in m.evidence:
            texts[(str(ev.get("source_type")), str(ev.get("source_id")))] = str(ev.get("content") or "")
    support, expansion, text_by_source = [], [], {}
    for s in sources:
        stype, sid = str(s.get("type")), str(s.get("id"))
        text = texts.get((stype, sid), "")
        text_by_source[sid] = text
        if stype not in ("teaching_material", "knowledge_node"):
            support.append(s)
            continue
        cov = _coverage(query, text)
        if ((_has_long_phrase(query, text) and cov >= 0.30)
                or (_has_topic_phrase(query, text) and cov >= 0.35)
                or cov >= 0.70):
            support.append(s)
        elif cov >= 0.12:
            expansion.append(s)
    if not support and not expansion and sources:
        # Synthetic/short evidence (tests, non-text sources): keep legacy behaviour.
        if all(len(texts.get(str(s.get("id")), "")) < 60 for s in sources):
            support = list(sources)
    return support, expansion, text_by_source


def _render_support(support: list[dict[str, Any]], texts: dict[str, str]
                    ) -> tuple[str, list[dict[str, Any]]]:
    lines, out = [], []
    for i, s in enumerate(support, 1):
        s = {**s, "label": f"S{i}"}
        out.append(s)
        content = texts.get(str(s["id"]), "")
        lines.append(
            f"[S{i}] source_type={s['type']} id={s['id']} revision={s.get('revision')}\n"
            f"{content[:3000]}")
    return "\n\n".join(lines), out


def _render_expansion(expansion: list[dict[str, Any]], texts: dict[str, str]
                      ) -> tuple[str, list[dict[str, Any]]]:
    rows, out = [], []
    for i, s in enumerate(expansion, 1):
        s = {**s, "label": f"R{i}"}
        out.append(s)
        meta = s.get("metadata") or {}
        title = meta.get("material_title") or s.get("revision") or ""
        page = meta.get("pdf_page_start")
        topic = (texts.get(str(s["id"]), "") or "").strip().split("\n")[0][:40]
        rows.append(f"[R{i}] 教辅《{title}》 PDF页 {page} — {topic}")
    return "\n".join(rows), out


def _assemble(modules: list[ModuleResult]) -> tuple[str, list[dict[str, Any]], list[str]]:
    lines: list[str] = []
    sources: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen: set[tuple[str, str]] = set()
    for m in modules:
        warnings.extend(m.warnings)
        for ev in m.evidence:
            src = next((s for s in m.sources if s.get("id") == ev.get("source_id")), None)
            if not src:
                continue
            key = (str(src.get("type")), str(src.get("id")))
            if key in seen:
                continue
            seen.add(key)
            label = f"S{len(sources) + 1}"
            sources.append({**src, "label": label, "module": m.module})
            content = str(ev.get("content") or "")
            lines.append(
                f"[{label}] source_type={src['type']} id={src['id']} "
                f"revision={src.get('revision')}\n{content[:3000]}"
            )
    return "\n\n".join(lines), sources, warnings


def _retrieval_query(user_message: str,
                     conversation_history: list[dict[str, Any]] | None) -> str:
    """Expand only a referential follow-up with the prior user question.

    A follow-up such as "这个事件有什么影响" carries no searchable terms of its
    own.  The previous *user* question supplies the referent, so the retrieval
    query becomes "这个事件有什么影响 辛亥革命的历史背景和影响".  This never
    reuses previous sources: the current turn still performs its own retrieval,
    under the current turn's resolved subject.
    """
    if not _is_referential(user_message):
        return user_message
    for item in reversed(conversation_history or []):
        if item.get("role") != "user":
            continue
        prior = str(item.get("content") or "").strip()
        if prior and prior != user_message:
            return f"{user_message} {prior}"
        break
    return user_message


def run(session_id: str, user_message: str,
        conversation_history: list[dict[str, Any]] | None = None,
        attachments: list[Any] | None = None,
        metadata: dict[str, Any] | None = None) -> Orchestration:
    r = route(user_message, conversation_history or [], attachments or [])
    modules: list[ModuleResult] = []
    if "qcore_question" in r.modules:
        modules.append(_qcore(user_message, r.subject))
    if "unified_retrieval" in r.modules:
        types = ("knowledge_node", "teaching_material")
        if r.intent in ("question_solve", "composite"):
            types = ("knowledge_node", "teaching_material", "qcore_question")
        query = _retrieval_query(user_message, conversation_history)
        modules.append(_retrieval(query, r.subject, types, top_k=5))
    if "learning_record" in r.modules:
        modules.append(_learning(user_message))
    if not modules:
        modules.append(ModuleResult("general_llm", "success"))
    context, sources, warnings = _assemble(modules)
    split_query = user_message
    if "unified_retrieval" in r.modules:
        split_query = _retrieval_query(user_message, conversation_history)
    support, expansion, texts = _split_evidence(split_query, modules, sources)
    context, sources = _render_support(support, texts)
    expansion_text, expansion = _render_expansion(expansion, texts)
    answer_mode = "grounded" if sources else "ai_generated"
    if any(m.answer_mode == "ai_generated" for m in modules) and not sources:
        answer_mode = "ai_generated"
    active = _update_context(session_id, r, sources, metadata or {})
    return Orchestration(r, modules, context, sources, answer_mode, warnings, active,
                         expansion_sources=expansion, expansion_context=expansion_text)


_ACTIVE: dict[str, dict[str, Any]] = {}


def _update_context(session_id: str, r: Route, sources: list[dict[str, Any]],
                    metadata: dict[str, Any]) -> dict[str, Any]:
    state = _ACTIVE.setdefault(session_id or "default", {})
    if r.subject:
        state["active_subject"] = r.subject
    if r.intent in ("question_solve", "composite"):
        q = next((s for s in sources if s["type"] == "qcore_question"), None)
        if q:
            state["active_question"] = q
    if r.intent in ("knowledge_query", "question_solve", "composite"):
        k = next((s for s in sources if s["type"] in ("knowledge_node", "teaching_material")), None)
        if k:
            state["active_knowledge_topic"] = k
    state["recent_intent"] = r.intent
    state["referenced_sources"] = sources[:10]
    if metadata.get("pending_task"):
        state["pending_task"] = metadata["pending_task"]
    return dict(state)


def inject_evidence_text(result: Orchestration) -> str:
    if not result.sources:
        return ""
    header = (
        "\n\n=== SYSTEM RETRIEVAL EVIDENCE (P4.1) ===\n"
        "Use these sources only as evidence. Cite [S#] for every factual claim. "
        "Do not state that evidence is absent when it is present below. "
        "Label AI-generated teaching as AI Generated, not as QCore or textbook fact. "
        "Do not introduce a persona preamble.\n"
    )
    return header + result.evidence_context


def format_sources(sources: list[dict[str, Any]]) -> str:
    if not sources:
        return ""
    lines = ["\n\n---\n来源："]
    for s in sources:
        t = s["type"]
        if t == "qcore_question":
            lines.append(f"[{s['label']}] QCore 题目 {s['id']} revision={s.get('revision')}")
        elif t == "teaching_material":
            meta = s.get("metadata") or {}
            lines.append(
                f"[{s['label']}] 教辅《{meta.get('material_title') or s.get('revision') or ''}》"
                f" 章节={meta.get('chapter') or ''} unit {s['id']} "
                f"PDF页 {meta.get('pdf_page_start')}"
            )
        elif t == "knowledge_node":
            meta = s.get("metadata") or {}
            lines.append(f"[{s['label']}] 知识节点 {meta.get('canonical_name') or s['id']} ({s['id']})")
        elif t == "learning_record":
            lines.append(f"[{s['label']}] 个人学习记录（本地只读）")
    return "\n".join(lines)
