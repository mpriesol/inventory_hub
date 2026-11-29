"""Private write-only login for reading xTrek orders from Atomer."""
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from inventory_hub.services import private_credential_files as storage


FILENAME = 'atomer-order-export.json'


class AtomerOrderCredentials(BaseModel):
    model_config = ConfigDict(extra='forbid', hide_input_in_errors=True)
    username: str = Field(min_length=1, max_length=200, repr=False)
    password: SecretStr = Field(min_length=1, max_length=500)

    @field_validator('username')
    @classmethod
    def clean_username(cls, value):
        if value != value.strip() or not value.isprintable():
            raise ValueError('Invalid username')
        return value


class AtomerOrderCredentialsError(Exception):
    def __init__(self, code, status):
        super().__init__(code)
        self.code, self.status = code, status


def _read() -> AtomerOrderCredentials | None:
    try:
        raw = storage.read(FILENAME)
        return AtomerOrderCredentials.model_validate_json(raw) if raw is not None else None
    except Exception:
        raise AtomerOrderCredentialsError('atomer_order_credentials_unavailable', 503) from None


def load() -> AtomerOrderCredentials:
    credentials = _read()
    if credentials is None:
        raise AtomerOrderCredentialsError('atomer_order_credentials_not_configured', 409)
    return credentials


def status() -> dict:
    return {'configured': _read() is not None}


def save(credentials: AtomerOrderCredentials) -> dict:
    try:
        storage.save_login(FILENAME, credentials.username, credentials.password.get_secret_value())
    except Exception:
        raise AtomerOrderCredentialsError('atomer_order_credentials_unavailable', 503) from None
    return {'configured': True}
