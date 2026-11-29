"""Add sanitized evidence of a rejected Upgates order collection window."""
from pathlib import Path
import psycopg2
from inventory_hub.settings import settings


def main():
    filename = '065_order_collection_window_evidence.sql'
    sql = Path(__file__).with_name('migrations') / filename
    if not sql.exists():
        sql = Path(__file__).resolve().parents[2] / 'infra' / 'db-init' / filename
    with psycopg2.connect(host=settings.DB_HOST, port=settings.DB_PORT, dbname=settings.DB_NAME,
                          user=settings.DB_USER, password=settings.DB_PASSWORD) as connection:
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock(691432165)')
            cursor.execute(sql.read_text(encoding='utf-8'))
    print('Order collection window evidence migration 065 ready')


if __name__ == '__main__':
    main()
