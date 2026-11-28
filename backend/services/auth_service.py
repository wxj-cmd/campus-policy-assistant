"""
用户认证服务
- bcrypt 密码加密
- JWT 双 Token 机制（Access Token + Refresh Token）
- 注册/登录/Token 刷新
"""
import os
import bcrypt
import jwt
from datetime import datetime, timedelta
from typing import Optional, Dict
from fastapi import Request

from backend import envloader  # noqa: F401  确保在读取 JWT_SECRET 前加载 .env
from backend.config import TRUST_PROXY_HEADERS
from backend.database import (
    get_user_by_username, create_user, add_audit_log,
    record_login_attempt, check_login_rate_limit
)

# JWT 配置（生产环境必须设置 JWT_SECRET 环境变量）
_JWT_SECRET = os.environ.get("JWT_SECRET")
if not _JWT_SECRET:
    import secrets
    _JWT_SECRET = secrets.token_hex(32)
    print(f"[WARNING] JWT_SECRET 未设置，已随机生成临时密钥: {_JWT_SECRET[:8]}..."
          f"\n         生产环境请设置环境变量 JWT_SECRET，否则重启后所有用户需重新登录")
JWT_SECRET = _JWT_SECRET
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 30  # 短期 Access Token
REFRESH_TOKEN_EXPIRE_DAYS = 7     # 长期 Refresh Token


def hash_password(password: str) -> str:
    """bcrypt 加密密码"""
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode('utf-8'), salt).decode('utf-8')


def verify_password(password: str, password_hash: str) -> bool:
    """验证密码"""
    return bcrypt.checkpw(password.encode('utf-8'), password_hash.encode('utf-8'))


def create_access_token(username: str, role: str) -> str:
    """创建短期 Access Token"""
    payload = {
        "sub": username,
        "role": role,
        "type": "access",
        "exp": datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
        "iat": datetime.utcnow()
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def create_refresh_token(username: str) -> str:
    """创建长期 Refresh Token"""
    payload = {
        "sub": username,
        "type": "refresh",
        "exp": datetime.utcnow() + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS),
        "iat": datetime.utcnow()
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_token(token: str) -> Optional[Dict]:
    """解码 Token"""
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None


def refresh_access_token(refresh_token: str) -> Optional[Dict]:
    """用 Refresh Token 换取新的 Access Token"""
    payload = decode_token(refresh_token)
    if not payload or payload.get("type") != "refresh":
        return None

    username = payload.get("sub")
    user = get_user_by_username(username)
    if not user or user["status"] != "active":
        return None

    new_access_token = create_access_token(username, user["role"])
    return {
        "access_token": new_access_token,
        "token_type": "bearer"
    }


def register_user(username: str, password: str, display_name: str,
                  college: str, email: str = "", phone: str = "",
                  ip_address: str = "") -> Dict:
    """用户注册。

    安全约束：注册入口永远只能创建 student 账号。
    教师/管理员账号由后台管理员通过 /api/admin/users/{id}/role 提升，
    不接受客户端传入的角色。
    """
    role = "student"
    # 检查用户名是否已存在
    existing = get_user_by_username(username)
    if existing:
        return {"success": False, "message": "该学号/工号已被注册"}

    # 密码强度检查
    if len(password) < 6:
        return {"success": False, "message": "密码长度不能少于6位"}

    # 加密密码
    password_hash = hash_password(password)

    # 创建用户
    user = create_user(
        username=username,
        password_hash=password_hash,
        display_name=display_name,
        college=college,
        role=role,
        email=email,
        phone=phone
    )

    if not user:
        return {"success": False, "message": "注册失败，请稍后重试"}

    # 记录审计日志
    add_audit_log(
        user_id=user["id"],
        username=username,
        action="register",
        detail={"role": role, "college": college},
        ip_address=ip_address
    )

    return {"success": True, "message": "注册成功"}


def login_user(username: str, password: str, ip_address: str = "") -> Dict:
    """用户登录"""
    # 检查登录限流
    if check_login_rate_limit(ip_address):
        return {
            "success": False,
            "message": "登录尝试过于频繁，请5分钟后再试",
            "rate_limited": True
        }

    # 查找用户
    user = get_user_by_username(username)
    if not user:
        record_login_attempt(ip_address, username, 0)
        return {"success": False, "message": "用户名或密码错误"}

    # 检查用户状态
    if user["status"] == "disabled":
        record_login_attempt(ip_address, username, 0)
        return {"success": False, "message": "该账号已被禁用，请联系管理员"}

    # 验证密码
    if not verify_password(password, user["password_hash"]):
        record_login_attempt(ip_address, username, 0)
        return {"success": False, "message": "用户名或密码错误"}

    # 登录成功
    record_login_attempt(ip_address, username, 1)

    # 生成 Token
    access_token = create_access_token(username, user["role"])
    refresh_token = create_refresh_token(username)

    # 记录审计日志
    add_audit_log(
        user_id=user["id"],
        username=username,
        action="login",
        ip_address=ip_address
    )

    return {
        "success": True,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "user": {
            "id": user["id"],
            "username": user["username"],
            "display_name": user["display_name"],
            "role": user["role"],
            "college": user["college"]
        }
    }


def get_current_user_from_token(token: str) -> Optional[Dict]:
    """从 Token 获取当前用户"""
    payload = decode_token(token)
    if not payload or payload.get("type") != "access":
        return None

    username = payload.get("sub")
    user = get_user_by_username(username)
    if not user or user["status"] != "active":
        return None

    return {
        "id": user["id"],
        "username": user["username"],
        "display_name": user["display_name"],
        "role": user["role"],
        "college": user["college"]
    }


def get_client_ip(request: Request) -> str:
    """获取客户端 IP。

    默认只信任直连 IP；仅在可信反向代理后显式设置
    TRUST_PROXY_HEADERS=true 时才解析 X-Forwarded-For。
    """
    if TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"
