"""Add invoice payment and service document fields without stock changes."""
from pathlib import Path
import psycopg2
from inventory_hub.settings import settings


def main():
    with psycopg2.connect(host=settings.DB_HOST, port=settings.DB_PORT, dbname=settings.DB_NAME,
                          user=settings.DB_USER, password=settings.DB_PASSWORD) as connection:
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock(691432160)')
            for name in ('060_invoice_workflows.sql', '077_invoice_offsets.sql', '079_invoice_payment_method.sql'):
                sql = Path(__file__).with_name('migrations') / name
                if not sql.exists():
                    sql = Path(__file__).resolve().parents[2] / 'infra' / 'db-init' / name
                cursor.execute(sql.read_text(encoding='utf-8'))
    print('Invoice workflow migrations 060, 077 and 079 ready')


if __name__ == '__main__':
    main()
