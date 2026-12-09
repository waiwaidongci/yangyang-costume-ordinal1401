from uuid import uuid4

from psycopg.types.json import Jsonb


SUMMARY = "id, name, checksum, row_count, created_at"


def insert(conn, name, checksum, rows, actor_id):
    created = conn.execute(
        f"INSERT INTO datasets(id,name,checksum,rows,row_count,created_by) "
        f"VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(name) DO NOTHING RETURNING {SUMMARY}",
        (uuid4(), name, checksum, Jsonb(rows), len(rows), actor_id),
    ).fetchone()
    if created:
        return created, True
    return conn.execute(f"SELECT {SUMMARY} FROM datasets WHERE name=%s", (name,)).fetchone(), False


def retrieve(conn, dataset_id):
    return conn.execute("SELECT * FROM datasets WHERE id=%s", (dataset_id,)).fetchone()


def lock_retrieve(conn, dataset_id):
    return conn.execute("SELECT * FROM datasets WHERE id=%s FOR UPDATE", (dataset_id,)).fetchone()


def replace_rows(conn, dataset_id, rows, checksum, row_count):
    return conn.execute(
        "UPDATE datasets SET rows=%s, checksum=%s, row_count=%s WHERE id=%s RETURNING id",
        (Jsonb(rows), checksum, row_count, dataset_id),
    ).fetchone()


def latest(conn, limit, offset):
    return conn.execute(
        f"SELECT {SUMMARY} FROM datasets ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()
