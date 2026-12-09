from deeptutor.capabilities.mastery.tools import MASTERY_TOOL_NAMES
from deeptutor.tools.builtin_specs import BUILTIN_TOOL_SPEC_BY_NAME
from deeptutor.tools.teaching_material import TeachingMaterialSearchTool, _excerpt, _terms


def test_teaching_material_tool_registered_and_mounted():
    assert "teaching_material_search" in BUILTIN_TOOL_SPEC_BY_NAME
    assert "teaching_material_search" in MASTERY_TOOL_NAMES
    tool = BUILTIN_TOOL_SPEC_BY_NAME["teaching_material_search"].create()
    assert isinstance(tool, TeachingMaterialSearchTool)
    assert tool.get_definition().name == "teaching_material_search"


def test_terms_and_excerpt_are_deterministic():
    terms = _terms("物质的分类 胶体")
    assert "物质" in terms
    assert "胶体" in terms
    text = "前缀" * 10 + "物质的分类与胶体" + "后缀" * 600
    excerpt = _excerpt(text, terms, limit=120)
    assert "物质的分类" in excerpt
    assert len(excerpt) <= 121
