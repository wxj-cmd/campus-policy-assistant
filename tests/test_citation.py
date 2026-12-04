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


def test_verify_citations_accepts_display_name_without_number_prefix():
    contexts = [
        {"metadata": {"source": "26、攀枝花学院学籍管理办法.pdf"}, "content": "..."},
        {"metadata": {"source": "60、攀枝花学院学生奖励表彰办法（2021年修订）.doc"}, "content": "..."},
    ]
    answer = (
        "根据《攀枝花学院学籍管理办法》和"
        "《攀枝花学院学生奖励表彰办法（2021年修订）》规定。"
    )
    result = verify_citations(answer, contexts)
    assert result["valid"] is True, f"展示名引用应通过校验，实际 {result['unknown']}"


def test_verify_citations_still_rejects_lookalike_fabrication():
    contexts = [{"metadata": {"source": "26、攀枝花学院学籍管理办法.pdf"}, "content": "..."}]
    answer = "根据《攀枝花学院完全不同的另一项制度》规定。"
    result = verify_citations(answer, contexts)
    assert result["valid"] is False
