from pwdlib import PasswordHash

_hasher = PasswordHash.recommended()

# Verified against when the user does not exist, so timing doesn't leak existence.
DUMMY_HASH = _hasher.hash("arbiter-dummy-password")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return _hasher.verify(password, password_hash)
