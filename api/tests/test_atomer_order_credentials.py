"""Persist only the server login used to read the Atomer order export."""
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from inventory_hub.services import atomer_order_credentials as service, sloger_credentials
from inventory_hub.settings import settings


class AtomerOrderCredentialTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root, self.public = folder / 'credentials', folder / 'public'
        self.public.mkdir()
        self.enterContext(patch.object(settings, 'SUPPLIER_CREDENTIALS_ROOT', self.root))
        self.enterContext(patch.object(settings, 'INVENTORY_DATA_ROOT', self.public))
        self.login = service.AtomerOrderCredentials(username='fixture-reader', password='fixture-password')

    def test_isolated_login_survives_restart_and_failed_rotation_without_disclosure(self):
        self.assertEqual(service.status(), {'configured': False})
        with self.assertRaises(service.AtomerOrderCredentialsError) as missing:
            service.load()
        self.assertEqual((missing.exception.code, missing.exception.status), ('atomer_order_credentials_not_configured', 409))
        self.assertEqual(service.save(self.login), {'configured': True})
        self.assertEqual(service.load(), self.login)
        self.assertNotIn('fixture-', repr(service.load()))
        self.assertFalse(sloger_credentials.status()['configured'])
        replacement = service.AtomerOrderCredentials(username='next-reader', password='next-password')
        with patch.object(os, 'replace', side_effect=OSError('next-password')), self.assertRaises(service.AtomerOrderCredentialsError) as rejected:
            service.save(replacement)
        self.assertEqual(str(rejected.exception), 'atomer_order_credentials_unavailable')
        self.assertEqual(service.load(), self.login)
        self.assertEqual(service.save(replacement), {'configured': True})
        self.assertEqual(service.status(), {'configured': True})
        self.assertEqual(service.load(), replacement)
        stored, = self.root.iterdir()
        self.assertEqual((stored.name, stat.S_IMODE(stored.stat().st_mode)), (service.FILENAME, 0o600))
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        self.assertEqual(list(self.public.iterdir()), [])

    def test_bad_file_and_unsafe_paths_fail_closed_without_exposing_source(self):
        service.save(self.login)
        dest = self.root / service.FILENAME
        dest.chmod(0o644)
        with self.assertRaises(service.AtomerOrderCredentialsError):
            service.load()
        dest.chmod(0o600)
        dest.write_text('invalid-secret-data')
        with self.assertRaises(service.AtomerOrderCredentialsError) as invalid:
            service.status()
        self.assertEqual((str(invalid.exception), invalid.exception.status), ('atomer_order_credentials_unavailable', 503))
        dest.unlink()
        target = self.public / 'exposed'
        dest.symlink_to(target)
        with self.assertRaises(service.AtomerOrderCredentialsError):
            service.save(self.login)
        self.assertFalse(target.exists())
        with patch.object(settings, 'SUPPLIER_CREDENTIALS_ROOT', self.public), self.assertRaises(service.AtomerOrderCredentialsError):
            service.save(self.login)

    def test_model_rejects_browser_session_or_blank_username_and_masks_password(self):
        for invalid in ({'cookie': 'fixture-session'}, {'username': '   '}, {'password': ''}):
            with self.assertRaises(ValidationError) as rejected:
                service.AtomerOrderCredentials(**{'username': 'user', 'password': 'fixture-input', **invalid})
            self.assertNotIn('fixture-', str(rejected.exception))
        self.assertNotIn('fixture-password', self.login.model_dump_json())
