"""Production-grade cryptography helpers: AES-256-GCM secret encryption & PBKDF2 password hashing."""

import base64
import hashlib
import hmac
import os
import secrets

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    HAS_AESGCM = True
except ImportError:
    HAS_AESGCM = False

PBKDF2_ITERATIONS = 600_000
ENC_PREFIX_GCM = "enc:v1:gcm:"
ENC_PREFIX_DEV = "enc:v1:dev:"

_cached_master_key: bytes | None = None


def _key_file_path() -> str:
    db_path = os.environ.get(
        "NXNATIVE_NEWS_DB_PATH",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "nxnative_news.db"),
    )
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), ".master.key")


def get_master_key() -> bytes:
    """Load 32-byte master key from NXNATIVE_MASTER_KEY env var or a 0600 keyfile outside SQLite."""
    global _cached_master_key
    if _cached_master_key is not None:
        return _cached_master_key

    env_key = os.environ.get("NXNATIVE_MASTER_KEY", "").strip()
    if env_key:
        # Derive a uniform 32-byte key from any user-supplied secret string
        _cached_master_key = hashlib.sha256(b"nxnative-master-v1:" + env_key.encode("utf-8")).digest()
        return _cached_master_key

    key_path = _key_file_path()
    os.makedirs(os.path.dirname(key_path), exist_ok=True)
    if os.path.isfile(key_path):
        with open(key_path, "rb") as f:
            raw = base64.urlsafe_b64decode(f.read().strip())
            if len(raw) == 32:
                _cached_master_key = raw
                return _cached_master_key

    # Auto-generate a 256-bit key with strict 0600 permissions
    raw = secrets.token_bytes(32)
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, base64.urlsafe_b64encode(raw) + b"\n")
    finally:
        os.close(fd)
    _cached_master_key = raw
    return _cached_master_key


def _derive_subkey(purpose: str) -> bytes:
    return hmac.new(get_master_key(), purpose.encode("utf-8"), hashlib.sha256).digest()


def _dev_stream_xor(key: bytes, nonce: bytes, data: bytes) -> bytes:
    """Fallback authenticated stream cipher for local Mac runs without cryptography wheel."""
    out = bytearray(len(data))
    counter = 0
    offset = 0
    while offset < len(data):
        block = hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        chunk = data[offset : offset + 32]
        for i, b in enumerate(chunk):
            out[offset + i] = b ^ block[i]
        offset += len(chunk)
        counter += 1
    return bytes(out)


def encrypt_secret(plaintext: str, aad: str = "secret") -> str:
    """Encrypt a secret string using AES-256-GCM (with authenticated AAD)."""
    if not plaintext:
        return ""
    if plaintext.startswith((ENC_PREFIX_GCM, ENC_PREFIX_DEV)):
        return plaintext

    pt_bytes = plaintext.encode("utf-8")
    aad_bytes = aad.encode("utf-8")

    if HAS_AESGCM:
        key = _derive_subkey("aes256-gcm-v1")
        nonce = secrets.token_bytes(12)
        ct = AESGCM(key).encrypt(nonce, pt_bytes, aad_bytes)
        return ENC_PREFIX_GCM + base64.urlsafe_b64encode(nonce + ct).decode("ascii")

    # Local dev fallback (Encrypt-then-MAC using HMAC-SHA256)
    enc_key = _derive_subkey("dev-enc-v1")
    mac_key = _derive_subkey("dev-mac-v1")
    nonce = secrets.token_bytes(16)
    ct = _dev_stream_xor(enc_key, nonce, pt_bytes)
    tag = hmac.new(mac_key, aad_bytes + nonce + ct, hashlib.sha256).digest()
    return ENC_PREFIX_DEV + base64.urlsafe_b64encode(nonce + tag + ct).decode("ascii")


def decrypt_secret(value: str, aad: str = "secret") -> str:
    """Decrypt a secret stored in SQLite. Transparently handles legacy unencrypted strings."""
    if not value:
        return ""
    aad_bytes = aad.encode("utf-8")

    if value.startswith(ENC_PREFIX_GCM):
        if not HAS_AESGCM:
            raise RuntimeError("cryptography package required to decrypt AES-256-GCM secrets")
        raw = base64.urlsafe_b64decode(value[len(ENC_PREFIX_GCM) :])
        nonce, ct = raw[:12], raw[12:]
        key = _derive_subkey("aes256-gcm-v1")
        return AESGCM(key).decrypt(nonce, ct, aad_bytes).decode("utf-8")

    if value.startswith(ENC_PREFIX_DEV):
        raw = base64.urlsafe_b64decode(value[len(ENC_PREFIX_DEV) :])
        nonce, tag, ct = raw[:16], raw[16:48], raw[48:]
        enc_key = _derive_subkey("dev-enc-v1")
        mac_key = _derive_subkey("dev-mac-v1")
        expected = hmac.new(mac_key, aad_bytes + nonce + ct, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected):
            raise ValueError("Secret authentication tag mismatch")
        return _dev_stream_xor(enc_key, nonce, ct).decode("utf-8")

    # Legacy plaintext value (will be re-encrypted on next save/migration)
    return value


def hash_password(password: str) -> str:
    """Hash a password with PBKDF2-HMAC-SHA256 (600,000 iterations + 16-byte salt)."""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${base64.urlsafe_b64encode(salt).decode('ascii')}${base64.urlsafe_b64encode(dk).decode('ascii')}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Constant-time PBKDF2 password verification."""
    try:
        algo, iters_s, salt_b64, dk_b64 = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iters = int(iters_s)
        salt = base64.urlsafe_b64decode(salt_b64)
        expected = base64.urlsafe_b64decode(dk_b64)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def hash_session_token(token: str) -> str:
    """Hash a session cookie token with SHA-256 before storing in SQLite."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def mask_value(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 4:
        return "••••"
    return "••••" + val[-4:]


def issue_webapp_token(ttl_sec: int = 86400) -> str:
    """Issue a short-lived HMAC-SHA256 signed token embedded in index.html for internal webapp API calls."""
    import time
    exp = int(time.time()) + ttl_sec
    nonce = secrets.token_urlsafe(12)
    payload = f"{exp}.{nonce}"
    key = _derive_subkey("webapp-api-token-v1")
    sig = hmac.new(key, payload.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    return f"{payload}.{sig}"


def verify_webapp_token(token: str) -> tuple[bool, bool]:
    """Verify a webapp API token. Returns (is_valid, is_expired)."""
    import time
    if not token or token.count(".") != 2:
        return False, False
    try:
        exp_s, nonce, sig = token.split(".", 2)
        exp = int(exp_s)
        if not nonce or len(sig) != 32:
            return False, False
        payload = f"{exp_s}.{nonce}"
        key = _derive_subkey("webapp-api-token-v1")
        expected = hmac.new(key, payload.encode("ascii"), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, expected):
            return False, False
        if int(time.time()) > exp:
            return False, True
        return True, False
    except Exception:
        return False, False
