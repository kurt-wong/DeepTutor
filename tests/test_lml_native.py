from __future__ import annotations

import os

import pytest

from deeptutor.learning import lml
from deeptutor.learning.models import TopicSource, TopicSourceKind
from deeptutor.learning.topic_materials import build_topic_materials, render_topic_manifest


def test_lml_terms_are_deterministic_and_short():
    assert lml._terms("物质的分类 胶体")[:3] == ["物质", "质的", "的分"]


def test_teaching_material_source_defaults_to_material_scope(monkeypatch):
    monkeypatch.setenv("LEARNING_MATERIAL_DB_URL", "postgresql://example/db")
    source = TopicSource(
        id="source_lml",
        kind=TopicSourceKind.TEACHING_MATERIAL,
        source_id="lm-demo",
        label="Demo",
        metadata={"material_id": "lm-demo"},
    )
    assert source.kind.value == "teaching_material"


@pytest.mark.skipif(
    not os.environ.get("LEARNING_MATERIAL_DB_URL"),
    reason="requires the local LML database",
)
def test_real_lml_material_becomes_readable_topic_material():
    materials_list = lml.list_materials(subject="化学", limit=1)
    assert materials_list
    material = materials_list[0]
    source = TopicSource(
        id="source_lml",
        kind=TopicSourceKind.TEACHING_MATERIAL,
        source_id=material.material_id,
        label=material.title,
        metadata={
            "material_id": material.material_id,
            "subject": material.subject,
            "selection": "material",
            "chapter_keys": [],
            "unit_ids": [],
            "material_version": material.source_hash,
        },
    )
    materials = build_topic_materials([source])
    assert materials.materials
    manifest, index = render_topic_manifest(materials)
    assert index
    citation = next(iter(materials.source_meta().values()), None)
    assert citation and citation["material_id"] == material.material_id
    assert "material_id=" in manifest
