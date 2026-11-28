from backend.services.citation import append_source_block, verify_citations


CONTEXTS = [
    {"metadata": {"source": "学籍管理办法.pdf"}, "content": "..."},
    {"metadata": {"source": "转专业办法.pdf"}, "content": "..."},
]


def test_append_source_block_adds_canonical_names():
    answer = "转专业需要满足条件。"
    result = append_source_block(answer, CONTEXTS)
    assert "参考依据：《学籍管理办法.pdf》" in result
    assert "《转专业办法.pdf》" in result


def test_append_source_block_does_not_duplicate():
    answer = "结论。\n\n参考依据：《学籍管理办法.pdf》"
    assert append_source_block(answer, CONTEXTS) == answer


def test_verify_citations_detects_fabricated_source():
    answer = "根据《不存在的制度.pdf》规定。"
    result = verify_citations(answer, CONTEXTS)
    assert result["valid"] is False
    assert result["unknown"] == ["不存在的制度.pdf"]
