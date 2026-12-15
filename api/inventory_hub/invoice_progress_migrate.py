"""Add private invoice follow-up lists, with no business-data backfill."""
from pathlib import Path
import psycopg2
from inventory_hub.settings import settings


def main():
    sql = Path(__file__).with_name('migrations') / '078_invoice_progress.sql'
    if not sql.exists():
        sql = Path(__file__).resolve().parents[2] / 'infra' / 'db-init' / '078_invoice_progress.sql'
    with psycopg2.connect(host=settings.DB_HOST, port=settings.DB_PORT, dbname=settings.DB_NAME,
                          user=settings.DB_USER, password=settings.DB_PASSWORD) as connection:
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock(691432178)')
            cursor.execute(sql.read_text(encoding='utf-8'))
    print('Invoice progress migration 078 ready')


if __name__ == '__main__':
    main()
