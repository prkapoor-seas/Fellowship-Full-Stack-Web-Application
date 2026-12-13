"""Copy and verify every web and analytics table from SQLite into empty Postgres DBs.

Run while writers are stopped for the final cutover. Neither SQLite source is
modified; destination databases must already have their PostgreSQL schemas.
"""

import argparse
import hashlib
import os
import sqlite3
from pathlib import Path

import psycopg
from psycopg import sql
from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parents[1]
WEB_TABLES = (
    'users', 'students', 'faculty', 'labs', 'fellowships',
    'saved_fellowships', 'applications', 'application_messages',
    'password_resets', 'ai_result_cache', 'ai_rate_events',
    'genai_description_comparisons', 'faculty_preferences',
    'student_preferences', 'matches',
)
ANALYTICS_TABLES = ('ab_events', 'genai_approach_ratings', 'genai_elo_events')
IDENTITY_COLUMNS = {
    'labs': 'lab_num', 'fellowships': 'fellowship_id',
    'applications': 'application_id', 'application_messages': 'message_id',
    'ai_rate_events': 'event_id', 'matches': 'match_id',
    'ab_events': 'id', 'genai_elo_events': 'id',
}


def fingerprint(row):
    digest = hashlib.sha256()
    for value in row:
        if value is None:
            item = b'N'
        elif isinstance(value, (bytes, memoryview)):
            item = b'B' + bytes(value)
        else:
            item = type(value).__name__.encode() + b':' + str(value).encode('utf-8')
        digest.update(len(item).to_bytes(8, 'big'))
        digest.update(item)
    return digest.hexdigest()


def copy_database(source_path, target, tables):
    source_uri = f'file:{Path(source_path).resolve()}?mode=ro'
    with sqlite3.connect(source_uri, uri=True) as source:
        source.execute('BEGIN')  # one consistent source snapshot
        names = {row[0] for row in source.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )}
        if names != set(tables):
            raise RuntimeError(f'{source_path}: table mismatch: missing={set(tables)-names}, extra={names-set(tables)}')
        with target.cursor() as cursor:
            for table in tables:
                cols = [row[1] for row in source.execute(f'PRAGMA table_info("{table}")')]
                query = sql.SQL('SELECT {} FROM {}').format(
                    sql.SQL(', ').join(map(sql.Identifier, cols)), sql.Identifier(table)
                )
                cursor.execute(query)
                if cursor.fetchone() is not None:
                    raise RuntimeError(f'Destination {table} is not empty; refusing to overwrite data')

                if table == 'saved_fellowships':
                    cursor.execute('SELECT 1 FROM legacy_orphaned_saved_fellowships LIMIT 1')
                    if cursor.fetchone() is not None:
                        raise RuntimeError('Destination legacy archive is not empty')

                quoted = ', '.join('"' + col + '"' for col in cols)
                rows = source.execute(f'SELECT {quoted} FROM "{table}"').fetchall()
                active_rows = rows
                orphan_rows = []
                if table == 'saved_fellowships':
                    students = {row[0] for row in source.execute('SELECT net_id FROM students')}
                    active_rows = [row for row in rows if row[0] in students]
                    orphan_rows = [row for row in rows if row[0] not in students]
                if rows:
                    insert = sql.SQL('INSERT INTO {} ({}) VALUES ({})').format(
                        sql.Identifier(table),
                        sql.SQL(', ').join(map(sql.Identifier, cols)),
                        sql.SQL(', ').join(sql.Placeholder() for _ in cols),
                    )
                    if active_rows:
                        cursor.executemany(insert, active_rows)
                    if orphan_rows:
                        archive = sql.SQL('INSERT INTO legacy_orphaned_saved_fellowships ({}) VALUES ({})').format(
                            sql.SQL(', ').join(map(sql.Identifier, cols)),
                            sql.SQL(', ').join(sql.Placeholder() for _ in cols),
                        )
                        cursor.executemany(archive, orphan_rows)

                cursor.execute(query)
                copied = cursor.fetchall()
                if table == 'saved_fellowships':
                    archive_query = sql.SQL('SELECT {} FROM legacy_orphaned_saved_fellowships').format(
                        sql.SQL(', ').join(map(sql.Identifier, cols))
                    )
                    cursor.execute(archive_query)
                    copied += cursor.fetchall()
                if sorted(map(fingerprint, rows)) != sorted(map(fingerprint, copied)):
                    raise RuntimeError(f'Content verification failed for {table}')
                suffix = f' ({len(orphan_rows)} archived orphans)' if orphan_rows else ''
                print(f'{table}: {len(rows)} rows verified{suffix}')

                column = IDENTITY_COLUMNS.get(table)
                if column:
                    highest = max((row[cols.index(column)] for row in rows), default=0)
                    cursor.execute('SELECT pg_get_serial_sequence(%s, %s)', (table, column))
                    sequence = cursor.fetchone()[0]
                    cursor.execute('SELECT setval(%s, %s, %s)',
                                   (sequence, highest or 1, bool(highest)))
        source.rollback()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--web-sqlite', required=True, type=Path)
    parser.add_argument('--analytics-sqlite', required=True, type=Path)
    parser.add_argument('--host', default='localhost')
    parser.add_argument('--port', type=int, default=5432)
    parser.add_argument('--web-database', default='labsatyale')
    parser.add_argument('--analytics-database', default='labsatyale_analytics')
    args = parser.parse_args()
    load_dotenv(ROOT / '.env')
    password = os.environ.get('POSTGRES_PASSWORD')
    if not password:
        raise RuntimeError('POSTGRES_PASSWORD is required')
    options = dict(host=args.host, port=args.port, user='labsatyale', password=password)
    with psycopg.connect(dbname=args.web_database, **options) as web, \
         psycopg.connect(dbname=args.analytics_database, **options) as analytics:
        try:
            copy_database(args.web_sqlite, web, WEB_TABLES)
            copy_database(args.analytics_sqlite, analytics, ANALYTICS_TABLES)
        except Exception:
            web.rollback()
            analytics.rollback()
            raise
    print('Both PostgreSQL databases committed with verified row contents.')


if __name__ == '__main__':
    main()
