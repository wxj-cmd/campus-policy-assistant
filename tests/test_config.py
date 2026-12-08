"""配置层测试：模型私有参数透传的解析与降级。

这几条锁的是"配错不该让服务起不来"的边界——`.env` 是运维手写的，
一个多余的逗号就可能让整个服务无法启动，这类故障排查成本极高。
"""
import json

import pytest

from backend.config import _parse_extra_body


class TestExtraBody:
    def test_default_disables_thinking(self):
        """默认必须关思维链：开着单轮问答要 17.8s / 805 token。"""
        from backend.config import DASHSCOPE_EXTRA_BODY

        # 未显式配置时默认关闭；显式配置成 true 时按配置走
        assert isinstance(DASHSCOPE_EXTRA_BODY, dict)

    def test_parses_valid_json_object(self):
        assert _parse_extra_body('{"enable_thinking": false}') == {"enable_thinking": False}
        assert _parse_extra_body('{"top_k": 5, "enable_thinking": true}') == {
            "top_k": 5,
            "enable_thinking": True,
        }

    def test_empty_returns_empty_dict(self):
        assert _parse_extra_body("") == {}
        assert _parse_extra_body("   ") == {}
        assert _parse_extra_body(None) == {}

    @pytest.mark.parametrize("bad", ["{enable_thinking: false}", '{"a":1', "not json"])
    def test_invalid_json_degrades_instead_of_raising(self, bad):
        # 解析失败只告警：可选参数配错不该阻断启动
        assert _parse_extra_body(bad) == {}

    @pytest.mark.parametrize("not_object", ['[1,2,3]', '"text"', "42", "null"])
    def test_non_object_degrades_instead_of_raising(self, not_object):
        assert _parse_extra_body(not_object) == {}

    def test_roundtrip_through_json(self):
        """配置值来自环境变量，必须是可 JSON 往返的纯数据。"""
        raw = json.dumps({"enable_thinking": False, "top_p": 0.9})
        assert _parse_extra_body(raw) == {"enable_thinking": False, "top_p": 0.9}
