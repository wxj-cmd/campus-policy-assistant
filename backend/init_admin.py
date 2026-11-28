"""
初始化管理员账号
用法:
    python backend/init_admin.py
    python backend/init_admin.py --username admin --password mypassword
    python backend/init_admin.py --username admin  # 交互式输入密码
"""
import sys
import os
import getpass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.database import init_database, get_user_by_username, create_user
from backend.services.auth_service import hash_password


def init_admin(username: str, password: str):
    """创建初始管理员账号"""
    init_database()

    existing = get_user_by_username(username)
    if existing:
        print(f"管理员账号 '{username}' 已存在，跳过创建")
        return

    if len(password) < 8:
        print("错误：密码长度不能少于 8 位")
        return

    password_hash = hash_password(password)
    user = create_user(
        username=username,
        password_hash=password_hash,
        display_name="超级管理员",
        college="信息中心",
        role="super_admin"
    )

    if user:
        print(f"超级管理员账号创建成功！")
        print(f"  用户名: {username}")
        print(f"  角色: super_admin")
    else:
        print("创建失败")


def parse_args():
    """解析命令行参数，支持 --username 和 --password"""
    args = {"username": None, "password": None}
    argv = sys.argv[1:]
    i = 0
    while i < len(argv):
        if argv[i] in ("--username", "-u") and i + 1 < len(argv):
            args["username"] = argv[i + 1]
            i += 2
        elif argv[i] in ("--password", "-p") and i + 1 < len(argv):
            args["password"] = argv[i + 1]
            i += 2
        elif argv[i] in ("--help", "-h"):
            print(__doc__)
            sys.exit(0)
        else:
            i += 1
    return args


if __name__ == "__main__":
    cli_args = parse_args()

    # 用户名：命令行参数 > 环境变量 > 默认值
    username = cli_args["username"] or os.environ.get("ADMIN_USERNAME", "admin")

    # 密码：命令行参数 > 环境变量 > 交互式输入
    password = cli_args["password"] or os.environ.get("ADMIN_PASSWORD")
    if not password:
        password = getpass.getpass(f"请输入管理员 '{username}' 的密码（至少8位）: ")
        confirm = getpass.getpass("请再次输入密码: ")
        if password != confirm:
            print("错误：两次输入的密码不一致")
            sys.exit(1)

    if not password:
        print("错误：密码不能为空")
        sys.exit(1)

    init_admin(username, password)
