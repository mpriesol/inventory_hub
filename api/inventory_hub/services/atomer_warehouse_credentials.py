"""Private write-only login for the distinct All4Net Extranet account."""
from inventory_hub.adapters.atomer_warehouse import WarehouseError
from inventory_hub.services import private_credential_files as storage
from inventory_hub.services.atomer_order_credentials import AtomerOrderCredentials

FILENAME = 'atomer-invoice-warehouse.json'


def read():
    try:
        raw = storage.read(FILENAME)
        return AtomerOrderCredentials.model_validate_json(raw) if raw else None
    except Exception:
        raise WarehouseError('credentials_unavailable', 503) from None


def load():
    value = read()
    if value is None:
        raise WarehouseError('credentials_missing')
    return value


def save(access):
    try:
        storage.save_login(FILENAME, access.username, access.password.get_secret_value())
    except Exception:
        raise WarehouseError('credentials_unavailable', 503) from None
    return {'configured': True}
