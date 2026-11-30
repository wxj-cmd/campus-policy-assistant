"""
数据库连接与模型定义
SQLite + WAL 模式，使用连接池复用连接
"""
import sqlite3
import json
import threading
from pathlib import Path
from contextlib import contextmanager
from typing import Optional, List, Dict
from backend.config import BASE_DIR

DB_PATH = BASE_DIR / "users.db"

# 线程级连接池（每个线程保持一个连接，利用 SQLite WAL 并发读）
_pool = threading.local()


def get_db() -> sqlite3.Connection:
    """获取当前线程的数据库连接（自动复用）"""
    conn = getattr(_pool, "conn", None)
    if conn is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(DB_PATH))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        _pool.conn = conn
    return conn


@contextmanager
def db_connection():
    """上下文管理器：自动 commit/rollback"""
    conn = get_db()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def init_database():
    """初始化数据库表结构与索引"""
    conn = get_db()
    c = conn.cursor()

    # 用户表
    c.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            display_name TEXT NOT NULL DEFAULT '',
            email TEXT DEFAULT '',
            phone TEXT DEFAULT '',
            college TEXT DEFAULT '',
            role TEXT NOT NULL DEFAULT 'student'
                CHECK(role IN ('student','teacher','admin','super_admin')),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK(status IN ('pending','active','disabled')),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # 对话表
    c.execute('''
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            title TEXT NOT NULL DEFAULT '新对话',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # 消息表
    c.execute('''
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
            content TEXT NOT NULL,
            sources TEXT DEFAULT '[]',
            tokens_used INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # 审计日志表
    c.execute('''
        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER REFERENCES users(id),
            username TEXT DEFAULT '',
            action TEXT NOT NULL,
            detail TEXT DEFAULT '{}',
            ip_address TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # 登录尝试表
    c.execute('''
        CREATE TABLE IF NOT EXISTS login_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ip_address TEXT NOT NULL,
            username TEXT DEFAULT '',
            success INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # 对话长期记忆摘要（由 Agent 在对话变长时自动生成）
    c.execute('''
        CREATE TABLE IF NOT EXISTS conversation_summaries (
            conversation_id INTEGER PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
            summary TEXT NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # 人工服务工单（Agent 判定无法自动解答时创建）
    c.execute('''
        CREATE TABLE IF NOT EXISTS escalations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER REFERENCES users(id),
            conversation_id INTEGER REFERENCES conversations(id) ON DELETE CASCADE,
            question TEXT NOT NULL,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open'
                CHECK(status IN ('open','processing','resolved','closed')),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # 性能索引（IF NOT EXISTS 语法 SQLite 3.27+ 支持）
    c.execute("CREATE INDEX IF NOT EXISTS idx_users_status ON users(status)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_users_role ON users(role)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_conv_user_id ON conversations(user_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_msg_conv_id ON messages(conversation_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_logs_action ON audit_logs(action)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_logs_created ON audit_logs(created_at)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_attempts_ip ON login_attempts(ip_address, created_at)")

    conn.commit()
    print("[OK] 数据库初始化完成")


# ==================== 用户操作 ====================

def create_user(username: str, password_hash: str, display_name: str,
                college: str, role: str = "student", email: str = "",
                phone: str = "") -> Optional[Dict]:
    """创建用户"""
    conn = get_db()
    try:
        conn.execute(
            '''INSERT INTO users (username, password_hash, display_name, college, role, email, phone)
               VALUES (?, ?, ?, ?, ?, ?, ?)''',
            (username, password_hash, display_name, college, role, email, phone)
        )
        conn.commit()
        user = get_user_by_username(username)
        return user
    except sqlite3.IntegrityError:
        return None
    finally:
        pass


def get_user_by_username(username: str) -> Optional[Dict]:
    """通过用户名获取用户"""
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM users WHERE username = ?", (username,))
    row = c.fetchone()
    return dict(row) if row else None


def get_user_by_id(user_id: int) -> Optional[Dict]:
    """通过 ID 获取用户"""
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM users WHERE id = ?", (user_id,))
    row = c.fetchone()
    return dict(row) if row else None


def update_user_status(user_id: int, status: str) -> bool:
    """更新用户状态"""
    conn = get_db()
    try:
        conn.execute("UPDATE users SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                     (status, user_id))
        conn.commit()
        return True
    except Exception:
        return False


def update_user_role(user_id: int, role: str) -> bool:
    """更新用户角色"""
    conn = get_db()
    try:
        conn.execute("UPDATE users SET role = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                     (role, user_id))
        conn.commit()
        return True
    except Exception:
        return False


def list_users(page: int = 1, page_size: int = 20, role: str = None,
               status: str = None, keyword: str = "") -> Dict:
    """用户列表（分页+筛选）"""
    conn = get_db()
    c = conn.cursor()

    conditions = []
    params = []
    if role:
        conditions.append("role = ?")
        params.append(role)
    if status:
        conditions.append("status = ?")
        params.append(status)
    if keyword:
        conditions.append("(username LIKE ? OR display_name LIKE ? OR college LIKE ?)")
        kw = f"%{keyword}%"
        params.extend([kw, kw, kw])

    where = "WHERE " + " AND ".join(conditions) if conditions else ""

    # 总数
    c.execute(f"SELECT COUNT(*) FROM users {where}", params)
    total = c.fetchone()[0]

    # 分页
    offset = (page - 1) * page_size
    c.execute(f"SELECT * FROM users {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
              params + [page_size, offset])
    rows = c.fetchall()
    # connection reused from pool

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [dict(r) for r in rows]
    }


# ==================== 对话操作 ====================

def create_conversation(user_id: int, title: str = "新对话") -> Optional[Dict]:
    """创建新对话"""
    conn = get_db()
    c = conn.cursor()
    c.execute("INSERT INTO conversations (user_id, title) VALUES (?, ?)", (user_id, title))
    conn.commit()
    conv_id = c.lastrowid
    c.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,))
    row = c.fetchone()
    return dict(row) if row else None


def get_user_conversations(user_id: int) -> List[Dict]:
    """获取用户的所有对话列表"""
    conn = get_db()
    c = conn.cursor()
    c.execute(
        "SELECT * FROM conversations WHERE user_id = ? ORDER BY updated_at DESC",
        (user_id,)
    )
    rows = c.fetchall()
    return [dict(r) for r in rows]


def get_conversation(conv_id: int) -> Optional[Dict]:
    """获取单个对话"""
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,))
    row = c.fetchone()
    return dict(row) if row else None


def update_conversation_title(conv_id: int, title: str) -> bool:
    """更新对话标题"""
    conn = get_db()
    try:
        conn.execute(
            "UPDATE conversations SET title = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (title, conv_id)
        )
        conn.commit()
        return True
    except Exception:
        return False


def delete_conversation(conv_id: int) -> bool:
    """删除对话（级联删除消息）"""
    conn = get_db()
    try:
        conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
        conn.commit()
        return True
    except Exception:
        return False


# ==================== 消息操作 ====================

def add_message(conversation_id: int, role: str, content: str,
                sources: list = None, tokens_used: int = 0) -> Optional[Dict]:
    """添加消息"""
    conn = get_db()
    c = conn.cursor()
    c.execute(
        "INSERT INTO messages (conversation_id, role, content, sources, tokens_used) VALUES (?, ?, ?, ?, ?)",
        (conversation_id, role, content, json.dumps(sources or []), tokens_used)
    )
    conn.commit()
    msg_id = c.lastrowid
    c.execute("SELECT * FROM messages WHERE id = ?", (msg_id,))
    row = c.fetchone()
    return dict(row) if row else None


def get_conversation_messages(conversation_id: int) -> List[Dict]:
    """获取对话的所有消息"""
    conn = get_db()
    c = conn.cursor()
    c.execute(
        "SELECT * FROM messages WHERE conversation_id = ? ORDER BY created_at ASC",
        (conversation_id,)
    )
    rows = c.fetchall()
    # connection reused from pool
    messages = []
    for r in rows:
        d = dict(r)
        try:
            d["sources"] = json.loads(d["sources"])
        except (json.JSONDecodeError, TypeError):
            d["sources"] = []
        messages.append(d)
    return messages


# ==================== 审计日志 ====================

def add_audit_log(user_id: int, username: str, action: str,
                  detail: dict = None, ip_address: str = ""):
    """添加审计日志"""
    conn = get_db()
    conn.execute(
        "INSERT INTO audit_logs (user_id, username, action, detail, ip_address) VALUES (?, ?, ?, ?, ?)",
        (user_id, username, action, json.dumps(detail or {}), ip_address)
    )
    conn.commit()
    # connection reused from pool


def get_audit_logs(page: int = 1, page_size: int = 20,
                   action: str = None, username: str = None) -> Dict:
    """获取审计日志（分页）"""
    conn = get_db()
    c = conn.cursor()

    conditions = []
    params = []
    if action:
        conditions.append("action = ?")
        params.append(action)
    if username:
        conditions.append("username LIKE ?")
        params.append(f"%{username}%")

    where = "WHERE " + " AND ".join(conditions) if conditions else ""

    c.execute(f"SELECT COUNT(*) FROM audit_logs {where}", params)
    total = c.fetchone()[0]

    offset = (page - 1) * page_size
    c.execute(f"SELECT * FROM audit_logs {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
              params + [page_size, offset])
    rows = c.fetchall()
    # connection reused from pool

    items = []
    for r in rows:
        d = dict(r)
        try:
            d["detail"] = json.loads(d["detail"])
        except (json.JSONDecodeError, TypeError):
            d["detail"] = {}
        items.append(d)

    return {"total": total, "page": page, "page_size": page_size, "items": items}


# ==================== 登录限流 ====================

def record_login_attempt(ip_address: str, username: str, success: int):
    """记录登录尝试"""
    conn = get_db()
    conn.execute(
        "INSERT INTO login_attempts (ip_address, username, success) VALUES (?, ?, ?)",
        (ip_address, username, success)
    )
    conn.commit()
    # connection reused from pool


def check_login_rate_limit(ip_address: str, max_attempts: int = 5,
                           window_minutes: int = 5) -> bool:
    """检查登录是否超过限流阈值，返回 True 表示被限制"""
    conn = get_db()
    c = conn.cursor()
    c.execute(
        '''SELECT COUNT(*) FROM login_attempts
           WHERE ip_address = ? AND success = 0
           AND created_at > datetime('now', ?)''',
        (ip_address, f'-{window_minutes} minutes')
    )
    count = c.fetchone()[0]
    return count >= max_attempts


# ==================== 对话记忆与人工工单 ====================

def get_conversation_summary(conversation_id: int) -> str:
    """读取对话长期摘要"""
    conn = get_db()
    row = conn.execute(
        "SELECT summary FROM conversation_summaries WHERE conversation_id = ?",
        (conversation_id,)
    ).fetchone()
    return row["summary"] if row else ""


def save_conversation_summary(conversation_id: int, summary: str) -> None:
    """写入或更新对话长期摘要"""
    conn = get_db()
    conn.execute(
        '''INSERT INTO conversation_summaries (conversation_id, summary, updated_at)
           VALUES (?, ?, CURRENT_TIMESTAMP)
           ON CONFLICT(conversation_id) DO UPDATE SET
               summary = excluded.summary,
               updated_at = CURRENT_TIMESTAMP''',
        (conversation_id, summary)
    )
    conn.commit()


def create_escalation(user_id: int, conversation_id: Optional[int],
                      question: str, reason: str) -> int:
    """创建转人工工单，返回工单 ID（conversation_id 可为空）"""
    conn = get_db()
    cursor = conn.execute(
        '''INSERT INTO escalations (user_id, conversation_id, question, reason)
           VALUES (?, ?, ?, ?)''',
        (user_id, conversation_id, question[:2000], reason[:500])
    )
    conn.commit()
    return cursor.lastrowid


def list_escalations(page: int = 1, page_size: int = 20,
                     status: str = None) -> Dict:
    """转人工工单列表（含提交人用户名）"""
    conn = get_db()
    where, params = "", []
    if status:
        where = "WHERE e.status = ?"
        params.append(status)
    total = conn.execute(
        f"SELECT COUNT(*) FROM escalations e {where}", params
    ).fetchone()[0]
    rows = conn.execute(
        f'''SELECT e.*, u.username, u.display_name
            FROM escalations e LEFT JOIN users u ON e.user_id = u.id
            {where} ORDER BY e.created_at DESC LIMIT ? OFFSET ?''',
        params + [page_size, (page - 1) * page_size]
    ).fetchall()
    return {
        "total": total,
        "page": page,
        "items": [dict(r) for r in rows],
    }


def update_escalation_status(escalation_id: int, status: str) -> bool:
    """更新工单状态"""
    if status not in ("open", "processing", "resolved", "closed"):
        return False
    conn = get_db()
    cursor = conn.execute(
        "UPDATE escalations SET status = ? WHERE id = ?",
        (status, escalation_id)
    )
    conn.commit()
    return cursor.rowcount > 0


def get_admin_overview() -> Dict:
    """后台数据概览：用户数、今日问答、角色分布"""
    conn = get_db()
    total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    today_chats = conn.execute(
        """SELECT COUNT(*) FROM messages
           WHERE role = 'user' AND date(created_at) = date('now','localtime')"""
    ).fetchone()[0]
    roles = conn.execute(
        "SELECT role, COUNT(*) AS count FROM users GROUP BY role"
    ).fetchall()
    return {
        "users": total_users,
        "todayChats": today_chats,
        "roleDistribution": [dict(r) for r in roles],
    }
