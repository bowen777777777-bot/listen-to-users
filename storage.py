import json
import sqlite3
from contextlib import contextmanager


@contextmanager
def connect(path):
    # 每次操作单独打开连接，HTTP 请求和后台线程各自使用自己的连接。
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize(path):
    with connect(path) as conn:
        # WAL 允许进度查询与写入交错进行，写事务仍由 SQLite 串行处理。
        conn.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS batches(
          id TEXT PRIMARY KEY, name TEXT, created TEXT, provenance TEXT,
          counts TEXT, rejected TEXT, running INTEGER DEFAULT 0,
          message TEXT DEFAULT '', mode TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS comments(
          id TEXT PRIMARY KEY, batch_id TEXT, content TEXT, source_id TEXT,
          date TEXT, source TEXT, url TEXT, rating TEXT, row_number INTEGER,
          status TEXT DEFAULT 'pending', method TEXT DEFAULT '', topics TEXT DEFAULT '[]',
          sentiment TEXT DEFAULT '待确认', severity INTEGER DEFAULT 1,
          evidence TEXT DEFAULT '', reason TEXT DEFAULT '', error TEXT DEFAULT '',
          original TEXT DEFAULT '', reviewer_note TEXT DEFAULT '', elapsed REAL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS priorities(
          batch_id TEXT, topic TEXT, priority TEXT, note TEXT, effort TEXT,
          PRIMARY KEY(batch_id,topic));
        CREATE TABLE IF NOT EXISTS calls(
          id INTEGER PRIMARY KEY, batch_id TEXT, created TEXT,
          reserved REAL, prompt_tokens INTEGER DEFAULT 0, completion_tokens INTEGER DEFAULT 0,
          estimated REAL DEFAULT 0, status TEXT DEFAULT 'reserved', model TEXT);
        CREATE TABLE IF NOT EXISTS audit(
          id INTEGER PRIMARY KEY, batch_id TEXT, created TEXT, action TEXT, details TEXT);
        """)
        # 启动时清理上次退出前的处理中标记，成功结果和费用预留继续保留。
        conn.execute("UPDATE batches SET running=0, message='上次任务中断，可继续处理。' WHERE running=1")
        conn.execute("UPDATE comments SET status='failed',error='任务中断，可重试。' WHERE status='analyzing'")


def unpack(row):
    value = dict(row)
    for key in ("topics", "counts", "rejected"):
        if key in value:
            value[key] = json.loads(value[key])
    return value
