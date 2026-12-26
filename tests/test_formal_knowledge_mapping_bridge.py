from deeptutor.learning.knowledge_bridge import qcore_revision_mapping
from deeptutor.learning.models import LearningEvidence, QuizAttempt


def test_revision_mapping_bridge_returns_qcore_envelope():
    envelope = {
        "available": True,
        "mapping_version": "v1",
        "status": "accepted",
        "nodes": [{"node_id": "kfch2:物理:n1", "role": "primary"}],
    }
    calls = []

    def fetch(qid, rid, include):
        calls.append((qid, rid, include))
        return envelope

    result = qcore_revision_mapping(fetch, "q1", "r1")
    assert result is envelope
    assert calls == [("q1", "r1", False)]


def test_attempt_and_evidence_retain_mapping_version():
    attempt = QuizAttempt(question_id="q1", revision_id="r1", source_type="qcore", mapping_version="v1")
    evidence = LearningEvidence(question_id="q1", revision_id="r1", source_type="qcore", mapping_version="v1")
    assert attempt.mapping_version == "v1"
    assert evidence.mapping_version == "v1"
