"""Secret handling: encryption at rest and masking in logs."""
from __future__ import annotations

import base64
import os
import shlex
from pathlib import Path

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

PASSPHRASE_ENV = "SPLUNK_DEPLOYER_PASSPHRASE"


class Vault:
    """Encrypts stored secrets.

    If SPLUNK_DEPLOYER_PASSPHRASE is set, the key is derived from it and never
    written to disk. Otherwise a random key file is kept beside the database.
    """

    def __init__(self, data_dir: Path):
        passphrase = os.environ.get(PASSPHRASE_ENV)
        if passphrase:
            salt_file = data_dir / "vault.salt"
            if not salt_file.exists():
                salt_file.write_bytes(os.urandom(16))
            kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt_file.read_bytes(), iterations=600_000)
            key = base64.urlsafe_b64encode(kdf.derive(passphrase.encode()))
            self.mode = "passphrase"
        else:
            key_file = data_dir / "vault.key"
            if not key_file.exists():
                key_file.write_bytes(Fernet.generate_key())
                try:
                    os.chmod(key_file, 0o600)
                except OSError:
                    pass
            key = key_file.read_bytes()
            self.mode = "keyfile"
        self._fernet = Fernet(key)

    def encrypt(self, value: str) -> str:
        return "enc:" + self._fernet.encrypt(value.encode()).decode() if value else ""

    def decrypt(self, value: str) -> str:
        if value.startswith("enc:"):
            return self._fernet.decrypt(value[4:].encode()).decode()
        return value


class Masker:
    """Replaces known secret values with **** before text is stored or shown."""

    def __init__(self, secrets: list[str]):
        variants: set[str] = set()
        for s in secrets:
            if s and len(s) >= 4:
                variants.add(s)
                variants.add(shlex.quote(s))
        self._secrets = sorted(variants, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for s in self._secrets:
            text = text.replace(s, "****")
        return text
