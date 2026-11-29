"""Server-only persistent Sloger login, separate from public supplier files.

The deployment supplies a private persistent mount. Credentials are protected by
OS ownership/permissions, not encrypted; only this service reads their contents.
"""
from inventory_hub.services import private_credential_files as storage
from inventory_hub.services.catalog import CatalogError
from inventory_hub.sloger_probe_types import SlogerCredentials


MAX_BYTES = storage.MAX_BYTES
FILENAME = "sloger.json"


def contains_secret(value, secrets: tuple[str, str]) -> bool:
    """Check actual strings before JSON escaping could obscure a credential."""
    if isinstance(value, str):
        return any(secret in value for secret in secrets)
    if isinstance(value, dict):
        return any(contains_secret(item, secrets) for item in value.values())
    if isinstance(value, list):
        return any(contains_secret(item, secrets) for item in value)
    return False


def _unavailable():
    return CatalogError("sloger_credentials_unavailable", "Stored Sloger credentials are unavailable", 503)


def _read() -> SlogerCredentials | None:
    raw = storage.read(FILENAME)
    return SlogerCredentials.model_validate_json(raw) if raw is not None else None


def load() -> SlogerCredentials:
    try:
        credentials = _read()
    except Exception:
        # Validation errors may contain complete input; never propagate them.
        raise _unavailable() from None
    if credentials is None:
        raise CatalogError("sloger_credentials_not_configured", "Save the Sloger login before starting a lookup", 409)
    return credentials


def status() -> dict:
    try:
        credentials = _read()
        return {"configured": credentials is not None, "username": credentials.username if credentials else None}
    except Exception:
        raise _unavailable() from None


def save(credentials: SlogerCredentials) -> dict:
    try:
        storage.save_login(FILENAME, credentials.username, credentials.password.get_secret_value())
    except Exception:
        raise _unavailable() from None
    return {"configured": True, "username": credentials.username}
