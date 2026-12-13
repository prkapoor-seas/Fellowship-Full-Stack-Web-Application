"""PostgreSQL connections for analytics; SQLite is limited to legacy tests."""

import os
import sqlite3


class PgCursor:
    def __init__(self, cursor):
        self._cursor = cursor

    def execute(self, sql, params=None):
        sql = sql.strip()
        if sql.upper() == 'BEGIN IMMEDIATE':
            # psycopg starts a transaction on the next statement automatically.
            return self
        self._cursor.execute(sql.replace('?', '%s'), params)
        return self

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    @property
    def rowcount(self):
        return self._cursor.rowcount

    def close(self):
        self._cursor.close()


class PgConnection:
    is_postgres = True

    def __init__(self, dsn):
        import psycopg
        self._conn = psycopg.connect(dsn, connect_timeout=10)

    @property
    def row_factory(self):
        return self._conn.row_factory

    @row_factory.setter
    def row_factory(self, factory):
        from psycopg.rows import dict_row
        self._conn.row_factory = dict_row if factory is sqlite3.Row else factory

    def cursor(self):
        return PgCursor(self._conn.cursor())

    def execute(self, sql, params=None):
        return self.cursor().execute(sql, params)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        self.close()


def connect(database=None, **kwargs):
    dsn = os.environ.get('ANALYTICS_DATABASE_URL')
    if dsn:
        if not dsn.startswith(('postgresql://', 'postgres://')):
            raise RuntimeError('ANALYTICS_DATABASE_URL must be a PostgreSQL URL')
        return PgConnection(dsn)
    if os.environ.get('ALLOW_SQLITE_TESTS') == '1':
        return sqlite3.connect(database or 'labsatyale.sqlite', **kwargs)
    raise RuntimeError('ANALYTICS_DATABASE_URL is required; configure PostgreSQL before starting analytics')


def is_postgres(conn):
    return getattr(conn, 'is_postgres', False)
