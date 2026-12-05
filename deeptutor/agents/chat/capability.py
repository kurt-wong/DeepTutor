"""Agentic chat capability."""

from __future__ import annotations

import asyncio
import os

from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.core.capability_protocol import TurnCapability
from deeptutor.core.context import UnifiedContext
from deeptutor.runtime.bootstrap.builtin_capabilities import builtin_capability_manifest
from deeptutor.runtime.stream_bus import StreamBus


class ChatCapability(TurnCapability):
    manifest = builtin_capability_manifest("chat")

    async def run(self, context: UnifiedContext, stream: StreamBus) -> None:
        # P4.1: one deterministic pre-turn orchestration for the real Chat path.
        # The feature flag keeps the original chat loop available unchanged.
        if os.environ.get("DEEPTUTOR_P41_ORCHESTRATOR", "1").strip().lower() not in {
            "0", "false", "off", "no"
        }:
            try:
                from deeptutor.services import chat_orchestrator

                result = await asyncio.to_thread(
                    chat_orchestrator.run,
                    context.session_id,
                    context.user_message,
                    context.conversation_history,
                    context.attachments,
                    context.metadata,
                )
                context.metadata["p41_orchestration"] = {
                    "intent": result.route.intent,
                    "modules": result.route.modules,
                    "reason": result.route.reason,
                    "answer_mode": result.answer_mode,
                    "warnings": result.warnings,
                    "sources": result.sources,
                }
                evidence = chat_orchestrator.inject_evidence_text(result)
                if evidence:
                    context.metadata["p41_evidence"] = evidence
                elif any(m in result.route.modules for m in ("unified_retrieval", "qcore_question")):
                    # A material/teaching request that produced no trusted source
                    # must abstain rather than present generic content as textbook.
                    context.metadata["p41_no_evidence"] = (
                        "\n\n=== NO TRUSTED EVIDENCE (P4.1) ===\n"
                        "No trusted Learning Material or QCore evidence was found for this request. "
                        "State explicitly that no reliable material evidence was found. "
                        "Do not present textbook/教辅 conclusions, do not invent citations or page numbers. "
                        "If you add general background, label it clearly as AI-generated general knowledge, "
                        "not as material-sourced evidence, and keep it brief.\n"
                    )
                context.metadata["p41_source_footer"] = chat_orchestrator.format_sources(result.sources)
                context.metadata["p41_sources"] = result.sources
                context.metadata["p41_expansion"] = result.expansion_context
                context.metadata["p41_expansion_sources"] = result.expansion_sources
                context.capability_output.event_metadata["p41_sources"] = result.sources
                context.capability_output.event_metadata["p41_intent"] = result.route.intent
            except Exception as exc:  # noqa: BLE001 - never break the original chat
                context.metadata["p41_orchestration"] = {
                    "intent": "unavailable",
                    "modules": [],
                    "warnings": [f"orchestrator failed: {exc}"],
                }

        pipeline = AgenticChatPipeline(language=context.language)
        await pipeline.run(context, stream)
        # Minimal student-visible source block: attach it to the final answer
        # only when the orchestrator produced real sources.  The original text
        # is untouched when the feature is off or the turn had no evidence.
        footer = context.metadata.get("p41_source_footer")
        if isinstance(footer, str) and footer.strip():
            current = str(context.capability_output.agent_output or "")
            if "来源：" not in current:
                context.capability_output.agent_output = f"{current}{footer}"
            await stream.content(
                footer,
                source="chat",
                stage="responding",
                metadata={"p41_source_footer": True},
            )
        elif "p41_sources" in context.metadata:
            # No trusted material evidence: make the AI-generated boundary
            # explicit instead of relying on the absence of a source footer.
            current = str(context.capability_output.agent_output or "")
            if "AI 生成" not in current and "非教材原文" not in current:
                note = "\n\n> AI 生成内容，非教材原文。"
                context.capability_output.agent_output = f"{current}{note}"
                await stream.content(
                    note,
                    source="chat",
                    stage="responding",
                    metadata={"p41_ai_label": True},
                )


        expansion = context.metadata.get("p41_expansion")
        if isinstance(expansion, str) and expansion.strip():
            block = (
                "\n\n---\n相关拓展（非答案依据，仅供延伸学习）：\n"
                + expansion
                + "\n> 以上为相关拓展材料，不作为当前问题的答案依据。"
            )
            current = str(context.capability_output.agent_output or "")
            context.capability_output.agent_output = f"{current}{block}"
            await stream.content(
                block,
                source="chat",
                stage="responding",
                metadata={"p41_expansion": True},
            )
