"""Create the durable outbound delivery queue."""

from pathlib import Path

import psycopg2

from inventory_hub.settings import settings


def main():
    name = "071_xtrek_delivery.sql"
    sql = Path(__file__).with_name("migrations") / name
    if not sql.exists():
        sql = Path(__file__).resolve().parents[2] / "infra" / "db-init" / name
    with psycopg2.connect(
        host=settings.DB_HOST,
        port=settings.DB_PORT,
        dbname=settings.DB_NAME,
        user=settings.DB_USER,
        password=settings.DB_PASSWORD,
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(691432169)")
            cursor.execute(sql.read_text(encoding="utf-8"))
    print("xTrek outbound delivery migration 071 ready")
