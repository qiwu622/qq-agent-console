"""Server-local administrator credentials; no plaintext password is persisted."""
import hashlib
import hmac
import secrets


def password_record(username, password):
    if not isinstance(username, str) or not username.strip() or len(username) > 120:
        raise ValueError('Administrator username is required')
    if not isinstance(password, str) or not 12 <= len(password) <= 1000:
        raise ValueError('Administrator password must contain 12–1000 characters')
    salt = secrets.token_bytes(32)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1, dklen=32)
    return dict(username=username.strip(), algorithm='scrypt-v1', salt=salt.hex(), digest=digest.hex())


def verify(record, username, password):
    try:
        if record['algorithm'] != 'scrypt-v1': return False
        salt, expected = bytes.fromhex(record['salt']), bytes.fromhex(record['digest'])
        if len(salt) != 32 or len(expected) != 32: return False
        actual = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(actual, expected) & hmac.compare_digest(username.encode(), record['username'].encode())
    except (KeyError, ValueError, TypeError, AttributeError):
        return False
