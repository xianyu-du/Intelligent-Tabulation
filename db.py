# db.py
import sqlite3
import json
from datetime import datetime
import config

def get_connection():
    return sqlite3.connect(config.DB_NAME)

def init_db():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("PRAGMA foreign_keys = ON")
    # 动态资料表
    cursor.execute('CREATE TABLE IF NOT EXISTS dynamic_profile (section_name TEXT PRIMARY KEY, content_json TEXT)')
    # 文件处理记录表
    cursor.execute('CREATE TABLE IF NOT EXISTS processed_files (file_name TEXT PRIMARY KEY, file_hash TEXT)')
    # 隐私信息配置表
    cursor.execute('CREATE TABLE IF NOT EXISTS privacy_config (field_name TEXT PRIMARY KEY, field_value TEXT, display_order INTEGER)')
    # 聊天会话表
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS chat_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    ''')
    # 聊天消息表
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
        )
    ''')
    
    # 初始化默认隐私字段
    cursor.execute("SELECT COUNT(*) FROM privacy_config")
    if cursor.fetchone()[0] == 0:
        default_privacy = [
            ('姓名', '', 0),
            ('电话', '', 1),
            ('邮箱', '', 2),
            ('身份证号', '', 3),
        ]
        cursor.executemany("INSERT INTO privacy_config VALUES (?, ?, ?)", default_privacy)
    
    conn.commit()
    conn.close()

def is_file_processed(file_name, file_hash):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM processed_files WHERE file_name=? AND file_hash=?", (file_name, file_hash))
    res = cursor.fetchone()
    conn.close()
    return res is not None

def record_file_hash(file_name, file_hash):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("INSERT OR REPLACE INTO processed_files VALUES (?, ?)", (file_name, file_hash))
    conn.commit()
    conn.close()

def get_full_profile():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT section_name, content_json FROM dynamic_profile")
    rows = cursor.fetchall()
    conn.close()
    return {row[0]: json.loads(row[1]) for row in rows}

def save_full_profile(full_data):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM dynamic_profile")
    for section, content in full_data.items():
        cursor.execute("INSERT INTO dynamic_profile VALUES (?, ?)", (section, json.dumps(content, ensure_ascii=False)))
    conn.commit()
    conn.close()

# ========= 隐私信息配置 =========
def get_privacy_config():
    """获取隐私配置列表"""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT field_name, field_value, display_order FROM privacy_config ORDER BY display_order")
    rows = cursor.fetchall()
    conn.close()
    return [{'field_name': row[0], 'field_value': row[1], 'display_order': row[2]} for row in rows]

def save_privacy_config(privacy_list):
    """保存隐私配置列表"""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM privacy_config")
    for item in privacy_list:
        cursor.execute("INSERT INTO privacy_config VALUES (?, ?, ?)", 
                      (item['field_name'], item.get('field_value', ''), item.get('display_order', 0)))
    conn.commit()
    conn.close()

def add_privacy_field(field_name, field_value=''):
    """添加隐私字段"""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT MAX(display_order) FROM privacy_config")
    max_order = cursor.fetchone()[0] or 0
    cursor.execute("INSERT OR IGNORE INTO privacy_config VALUES (?, ?, ?)", 
                  (field_name, field_value, max_order + 1))
    conn.commit()
    conn.close()

def delete_privacy_field(field_name):
    """删除隐私字段"""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM privacy_config WHERE field_name=?", (field_name,))
    conn.commit()
    conn.close()

def update_privacy_value(field_name, field_value):
    """更新隐私字段值"""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE privacy_config SET field_value=? WHERE field_name=?", (field_value, field_name))
    conn.commit()
    conn.close()


# ========= 聊天历史 =========
def create_chat_session(title='新会话'):
    conn = get_connection()
    cursor = conn.cursor()
    now = datetime.now().isoformat(timespec='seconds')
    cursor.execute(
        "INSERT INTO chat_sessions (title, created_at, updated_at) VALUES (?, ?, ?)",
        (title, now, now)
    )
    session_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return session_id


def list_chat_sessions(limit=100):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, title, created_at, updated_at FROM chat_sessions ORDER BY updated_at DESC LIMIT ?",
        (limit,)
    )
    rows = cursor.fetchall()
    conn.close()
    return [
        {
            'id': row[0],
            'title': row[1],
            'created_at': row[2],
            'updated_at': row[3],
        }
        for row in rows
    ]


def get_chat_messages(session_id, limit=200):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, session_id, role, content, created_at FROM chat_messages WHERE session_id=? ORDER BY id ASC LIMIT ?",
        (session_id, limit)
    )
    rows = cursor.fetchall()
    conn.close()
    return [
        {
            'id': row[0],
            'session_id': row[1],
            'role': row[2],
            'content': row[3],
            'created_at': row[4],
        }
        for row in rows
    ]


def add_chat_message(session_id, role, content):
    conn = get_connection()
    cursor = conn.cursor()
    now = datetime.now().isoformat(timespec='seconds')
    cursor.execute(
        "INSERT INTO chat_messages (session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
        (session_id, role, content, now)
    )
    cursor.execute(
        "UPDATE chat_sessions SET updated_at=? WHERE id=?",
        (now, session_id)
    )
    msg_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return msg_id


def update_chat_session_title(session_id, title):
    conn = get_connection()
    cursor = conn.cursor()
    now = datetime.now().isoformat(timespec='seconds')
    cursor.execute(
        "UPDATE chat_sessions SET title=?, updated_at=? WHERE id=?",
        (title, now, session_id)
    )
    conn.commit()
    conn.close()


def delete_chat_session(session_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM chat_messages WHERE session_id=?", (session_id,))
    cursor.execute("DELETE FROM chat_sessions WHERE id=?", (session_id,))
    conn.commit()
    conn.close()