"""安全回归测试：防止已修复的越权与密钥问题复发。"""
import inspect
from pathlib import Path

from backend.services import auth_service
from backend.app import RegisterRequest


def test_register_request_has_no_role_field():
    """注册请求体不接受客户端声明角色。"""
    assert "role" not in RegisterRequest.model_fields


def test_register_user_does_not_accept_role():
    """注册服务函数签名中不存在 role 参数。"""
    params = inspect.signature(auth_service.register_user).parameters
    assert "role" not in params


def test_no_hardcoded_api_key_in_source():
    """源码中不得出现真实形态的 API Key。"""
    source = Path("backend/config.py").read_text(encoding="utf-8")
    assert 'os.environ.get("DASHSCOPE_API_KEY", "")' in source
    assert "sk-ws-" not in source
