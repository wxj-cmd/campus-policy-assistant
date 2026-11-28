"""敏感词过滤模块

词库文件：backend/敏感词.txt（每行一个词，UTF-8，# 开头为注释/分类标题）

对外接口：
- contains_sensitive(text) -> (是否命中 bool, 命中的第一个敏感词)  输入拦截用
- mask(text) -> str                                               输出脱敏用（替换为 *）
- reload() -> list                                                手动重新加载

词库文件修改后会自动检测 mtime 并重新加载，无需重启服务。
"""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
WORD_FILE = BASE_DIR / "敏感词.txt"

_words = []
_last_mtime = None


def load() -> list:
    """重新从词库文件加载敏感词"""
    global _words, _last_mtime
    _words = []
    if WORD_FILE.exists():
        with open(WORD_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    _words.append(line)
        _last_mtime = WORD_FILE.stat().st_mtime
    # 长词优先：保证 mask 时先替换完整词，避免短词残留（如先"管理员密码"后"密码"）
    _words.sort(key=len, reverse=True)
    return _words


def reload() -> list:
    """手动重新加载词库（供管理端调用）"""
    return load()


def _refresh_if_changed():
    """词库文件被修改后自动热加载"""
    if not WORD_FILE.exists():
        return
    try:
        mtime = WORD_FILE.stat().st_mtime
    except OSError:
        return
    if mtime != _last_mtime:
        load()


def contains_sensitive(text: str):
    """检测输入是否包含敏感词，返回 (是否命中, 第一个命中的词)"""
    if not text:
        return False, None
    _refresh_if_changed()
    for w in _words:
        if w in text:
            return True, w
    return False, None


def mask(text: str) -> str:
    """把文本中的敏感词替换为等长的 *"""
    if not text:
        return text
    _refresh_if_changed()
    for w in _words:
        if w in text:
            text = text.replace(w, "*" * len(w))
    return text


# 首次导入即加载
load()
