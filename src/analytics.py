"""Bounded, read-only SQL over company tables and normalized logs."""
import sqlite3
import time
from .config import INDEX
from .ingestion import readonly

FUNCTIONS = set('count sum total avg min max round abs coalesce ifnull nullif lower upper substr length replace instr trim ltrim rtrim date datetime time julianday strftime unixepoch typeof group_concat like row_number'.split())


def schema():
    with readonly(INDEX) as db:
        return '\n'.join(row[0] for row in db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'rq_%'"))


def run_sql(sql, max_rows=200, timeout=3, *, parameters=()):
    with readonly(INDEX) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'rq_%'")}
        def authorize(action, arg1, arg2, database, trigger):
            if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_READ and arg1 in tables:
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_FUNCTION and (arg2 or '').lower() in FUNCTIONS:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        db.set_authorizer(authorize)
        deadline = time.monotonic() + timeout
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        cursor = db.execute(sql, parameters)
        if not cursor.description:
            raise ValueError('Only queries returning rows are supported')
        columns = [c[0] for c in cursor.description]
        rows = cursor.fetchmany(max_rows + 1)
        return {'sql': sql, 'parameters': list(parameters), 'columns': columns, 'rows': rows[:max_rows],
                'truncated': len(rows) > max_rows, 'note': 'Log numeric fields are TEXT: CAST explicitly. Monetary sums should round to integer paise before adding. Payment lifecycle rows are not distinct transactions.'}
