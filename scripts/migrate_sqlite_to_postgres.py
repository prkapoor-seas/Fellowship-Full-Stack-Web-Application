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
OPTIONAL_WEB_TABLES = {
    'application_messages', 'ai_result_cache', 'ai_rate_events',
    'genai_description_comparisons',
}
OPTIONAL_ANALYTICS_TABLES = {'genai_approach_ratings', 'genai_elo_events'}
LEGACY_STANDING_RANKS = {
    '2026': 4, '2027': 3, '2028': 2, '2029': 1,
    'Freshman': 1, 'Sophomore': 2, 'Junior': 3, 'Senior': 4, 'Masters': 5,
}
LEGACY_STANDING_NAMES = {1: 'Freshman', 2: 'Sophomore', 3: 'Junior', 4: 'Senior', 5: 'Masters'}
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


def with_legacy_standings(table, columns, rows):
    """Fill fields introduced after the older Minikube SQLite schema."""
    if table == 'students' and 'academic_standing' not in columns:
        index = columns.index('class_year')
        converted = []
        for row in rows:
            year = row[index]
            rank = LEGACY_STANDING_RANKS.get(str(year)) if year is not None else None
            if year is not None and rank is None:
                raise RuntimeError(f'Unknown legacy student class year: {year}')
            converted.append((*row, LEGACY_STANDING_NAMES.get(rank)))
        return columns + ['academic_standing'], converted
    if table == 'fellowships' and 'minimum_standing_rank' not in columns:
        index = columns.index('class_years')
        converted = []
        for row in rows:
            values = [part.strip() for part in (row[index] or '').split(',') if part.strip()]
            unknown = [value for value in values if value not in LEGACY_STANDING_RANKS]
            if unknown:
                raise RuntimeError(f'Unknown legacy fellowship class years: {unknown}')
            rank = min((LEGACY_STANDING_RANKS[value] for value in values), default=1)
            converted.append((*row, rank))
        return columns + ['minimum_standing_rank'], converted
    return columns, rows


def copy_database(source_path, target, tables):
    source_uri = f'file:{Path(source_path).resolve()}?mode=ro'
    with sqlite3.connect(source_uri, uri=True) as source:
        source.execute('BEGIN')  # one consistent source snapshot
        names = {row[0] for row in source.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )}
        optional = OPTIONAL_WEB_TABLES if tables == WEB_TABLES else OPTIONAL_ANALYTICS_TABLES
        missing = set(tables) - names
        extra = names - set(tables)
        if missing - optional or extra:
            raise RuntimeError(f'{source_path}: table mismatch: missing={missing-optional}, extra={extra}')
        with target.cursor() as cursor:
            for table in tables:
                exists = table in names
                cols = ([row[1] for row in source.execute(f'PRAGMA table_info("{table}")')]
                        if exists else [])
                cursor.execute(sql.SQL('SELECT 1 FROM {} LIMIT 1').format(sql.Identifier(table)))
                if cursor.fetchone() is not None:
                    raise RuntimeError(f'Destination {table} is not empty; refusing to overwrite data')

                if table == 'saved_fellowships':
                    cursor.execute('SELECT 1 FROM legacy_orphaned_saved_fellowships LIMIT 1')
                    if cursor.fetchone() is not None:
                        raise RuntimeError('Destination legacy archive is not empty')

                quoted = ', '.join('"' + col + '"' for col in cols)
                rows = (source.execute(f'SELECT {quoted} FROM "{table}"').fetchall()
                        if exists else [])
                insert_cols, insert_rows = with_legacy_standings(table, cols, rows)
                active_rows = rows
                orphan_rows = []
                if table == 'saved_fellowships':
                    students = {row[0] for row in source.execute('SELECT net_id FROM students')}
                    active_rows = [row for row in rows if row[0] in students]
                    orphan_rows = [row for row in rows if row[0] not in students]
                if rows:
                    insert = sql.SQL('INSERT INTO {} ({}) VALUES ({})').format(
                        sql.Identifier(table),
                        sql.SQL(', ').join(map(sql.Identifier, insert_cols)),
                        sql.SQL(', ').join(sql.Placeholder() for _ in insert_cols),
                    )
                    if active_rows:
                        cursor.executemany(insert, insert_rows if table != 'saved_fellowships' else active_rows)
                    if orphan_rows:
                        archive = sql.SQL('INSERT INTO legacy_orphaned_saved_fellowships ({}) VALUES ({})').format(
                            sql.SQL(', ').join(map(sql.Identifier, cols)),
                            sql.SQL(', ').join(sql.Placeholder() for _ in cols),
                        )
                        cursor.executemany(archive, orphan_rows)

                if exists:
                    query = sql.SQL('SELECT {} FROM {}').format(
                        sql.SQL(', ').join(map(sql.Identifier, cols)), sql.Identifier(table)
                    )
                    cursor.execute(query)
                    copied = cursor.fetchall()
                else:
                    copied = []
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
                    highest = max((row[cols.index(column)] for row in rows), default=0) if exists else 0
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
