"""轻量 .env 加载器。

不依赖 python-dotenv：按 KEY=VALUE 解析项目根目录的 .env，
只填补当前进程中尚未设置的环境变量，避免覆盖部署平台注入的配置。
"""
from pathlib import Path
import os

ROOT = Path(__file__).resolve().parent.parent


def load_env(path: str | Path | None = None) -> None:
    """从 .env 文件加载环境变量；文件不存在时静默跳过。"""
    env_path = Path(path) if path else ROOT / ".env"
    if not env_path.is_file():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_env()
