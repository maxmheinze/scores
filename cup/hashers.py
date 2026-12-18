"""Accept password hashes imported from Zuluru (PHP password_hash, bcrypt "$2y$").

Imported users keep their existing password. Django re-hashes the password with the
preferred hasher (Argon2) the first time the user logs in successfully.
"""

import bcrypt
from django.contrib.auth.hashers import BasePasswordHasher, mask_hash
from django.utils.crypto import constant_time_compare


class ZuluruBcryptHasher(BasePasswordHasher):
    algorithm = "zuluru_bcrypt"

    def salt(self):  # never used to create new hashes
        return ""

    def encode(self, password, salt):
        raise NotImplementedError("Only used to verify imported hashes")

    @staticmethod
    def from_php_hash(php_hash: str) -> str:
        return f"zuluru_bcrypt${php_hash}"

    def decode(self, encoded):
        algorithm, php_hash = encoded.split("$", 1)
        assert algorithm == self.algorithm
        return {"algorithm": algorithm, "hash": php_hash, "salt": php_hash[:29]}

    def verify(self, password, encoded):
        php_hash = self.decode(encoded)["hash"]
        normalized = php_hash.replace("$2y$", "$2b$", 1).encode()
        try:
            computed = bcrypt.hashpw(password.encode(), normalized)
        except ValueError:
            return False
        return constant_time_compare(computed, normalized)

    def safe_summary(self, encoded):
        return {"algorithm": self.algorithm, "hash": mask_hash(self.decode(encoded)["hash"])}

    def must_update(self, encoded):
        return True

    def harden_runtime(self, password, encoded):
        pass
