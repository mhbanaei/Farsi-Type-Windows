"""Google sign-in for Persian Dictation.

OAuth 2.0 Authorization Code flow with PKCE (RFC 7636) and a loopback
redirect (RFC 8252) for desktop apps.

- No client secret, API key or token is stored in the source code.
- The OAuth client ID (and optional client secret and Cloud project ID)
  come from environment variables or a local, non-committed oauth.json.
- Tokens are encrypted with Windows DPAPI (CryptProtectData) and stay in
  %LOCALAPPDATA%\\PersianDictation\\auth.dat for the current Windows user.
"""

import base64
import ctypes
import hashlib
import http.server
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from ctypes import wintypes
from pathlib import Path

AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
USERINFO_ENDPOINT = "https://openidconnect.googleapis.com/v1/userinfo"
REVOKE_ENDPOINT = "https://oauth2.googleapis.com/revoke"
SCOPES = ("openid email profile "
          "https://www.googleapis.com/auth/cloud-platform")
USER_AGENT = "PersianDictation"
DPAPI_ENTROPY = b"PersianDictation.Auth.v1"


class AuthError(Exception):
    """Sign-in problem with a message that is safe to show to the user."""

    def __init__(self, message, code=""):
        super().__init__(message)
        self.code = code


# ── Local OAuth client configuration (never from the repository) ────────────

def load_client_config(data_dir):
    """Read OAuth client settings from env vars and an optional oauth.json.

    Keys: client_id, client_secret, project_id.
    Environment variables: PD_GOOGLE_CLIENT_ID, PD_GOOGLE_CLIENT_SECRET,
    PD_GOOGLE_PROJECT_ID. The oauth.json file lives in the app data folder.
    """
    cfg = {"client_id": "", "client_secret": "", "project_id": ""}
    path = Path(data_dir) / "oauth.json"
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key in cfg:
                    value = data.get(key)
                    if isinstance(value, str):
                        cfg[key] = value.strip()
    except Exception:
        pass
    env = {
        "client_id": os.environ.get("PD_GOOGLE_CLIENT_ID", ""),
        "client_secret": os.environ.get("PD_GOOGLE_CLIENT_SECRET", ""),
        "project_id": os.environ.get("PD_GOOGLE_PROJECT_ID", ""),
    }
    for key, value in env.items():
        if value and value.strip():
            cfg[key] = value.strip()
    return cfg


# ── OAuth helpers ───────────────────────────────────────────────────────────

def pkce_pair():
    """Return (code_verifier, S256 code_challenge)."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_auth_url(client_id, redirect_uri, state, challenge, scopes=SCOPES,
                   endpoint=None):
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scopes,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
    }
    return (endpoint or AUTH_ENDPOINT) + "?" + urllib.parse.urlencode(params)


def _error_detail(raw, fallback):
    try:
        obj = json.loads(raw)
    except Exception:
        return fallback
    if isinstance(obj, dict):
        err = obj.get("error")
        desc = obj.get("error_description")
        if isinstance(err, dict):
            err = err.get("message") or err.get("status")
        if desc:
            return f"{err}: {desc}" if err else str(desc)
        if err:
            return str(err)
    return fallback


def _token_request(form, token_endpoint=None, timeout=25):
    endpoint = token_endpoint or TOKEN_ENDPOINT
    data = urllib.parse.urlencode(form).encode("utf-8")
    req = urllib.request.Request(endpoint, data=data, headers={
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            raw = e.read().decode("utf-8", "replace")
        except Exception:
            raw = ""
        code = ""
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                code = str(parsed.get("error") or "")
        except Exception:
            pass
        if code == "invalid_grant":
            raise AuthError("Google sign-in expired. Sign in again.",
                            code) from e
        detail = _error_detail(raw, f"HTTP {e.code}")
        raise AuthError("Google sign-in failed: " + detail[:160], code) from e
    except urllib.error.URLError as e:
        raise AuthError("Cannot reach Google sign-in. Check the internet "
                        "connection.") from e
    except Exception as e:
        raise AuthError("Google sign-in returned an invalid response.") from e
    try:
        obj = json.loads(raw)
    except Exception as e:
        raise AuthError("Google sign-in returned an invalid response.") from e
    if not isinstance(obj, dict):
        raise AuthError("Google sign-in returned an invalid response.")
    return obj


def fetch_userinfo(access_token, endpoint=None, timeout=15):
    endpoint = endpoint or USERINFO_ENDPOINT
    req = urllib.request.Request(endpoint, headers={
        "Authorization": "Bearer " + access_token,
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            obj = json.loads(resp.read().decode("utf-8", "replace"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _email_from_id_token(id_token):
    try:
        payload = str(id_token).split(".")[1]
        payload += "=" * (-len(payload) % 4)
        obj = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
        return str(obj.get("email") or ""), str(obj.get("name") or "")
    except Exception:
        return "", ""


class _CallbackServer:
    """One-shot loopback HTTP server that receives the OAuth redirect."""

    def __init__(self):
        outer = self
        self.event = threading.Event()
        self.query = {}
        self.received = False

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self_h):
                parsed = urllib.parse.urlsplit(self_h.path)
                if parsed.path != "/callback":
                    self_h.send_response(404)
                    self_h.send_header("Content-Type",
                                       "text/html; charset=utf-8")
                    self_h.end_headers()
                    self_h.wfile.write(b"Not found")
                    return
                outer.query = {
                    k: v[-1] for k, v in urllib.parse.parse_qs(
                        parsed.query, keep_blank_values=True).items()
                }
                outer.received = True
                body = (
                    "<!doctype html><meta charset='utf-8'>"
                    "<title>Persian Dictation</title>"
                    "<body style='font-family:Segoe UI,Arial;background:#1c1c1c;"
                    "color:#f2f2f2;text-align:center;padding-top:80px'>"
                    "<h2>Persian Dictation</h2>"
                    "<p>Sign-in is done. You can close this tab and return "
                    "to the app.</p></body>"
                ).encode("utf-8")
                try:
                    self_h.send_response(200)
                    self_h.send_header("Content-Type",
                                       "text/html; charset=utf-8")
                    self_h.send_header("Content-Length", str(len(body)))
                    self_h.send_header("Cache-Control", "no-store")
                    self_h.end_headers()
                    self_h.wfile.write(body)
                except Exception:
                    pass
                outer.event.set()

            def log_message(self_h, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0),
                                                     Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.redirect_uri = f"http://127.0.0.1:{self.port}/callback"
        self._thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.1},
            daemon=True)
        self._thread.start()

    def wait(self, timeout):
        return self.event.wait(timeout)

    def close(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass


def sign_in_flow(client_config, scopes=SCOPES, timeout=180, open_browser=None,
                 on_status=None, auth_endpoint=None, token_endpoint=None,
                 userinfo_endpoint=None):
    """Open the system browser, wait for the redirect, return tokens."""
    client_id = str((client_config or {}).get("client_id") or "").strip()
    client_secret = str((client_config or {}).get("client_secret") or "").strip()
    if not client_id:
        raise AuthError("Google sign-in is not configured in this build.")
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(24)
    server = _CallbackServer()
    try:
        url = build_auth_url(client_id, server.redirect_uri, state, challenge,
                             scopes, auth_endpoint)
        if on_status:
            on_status("Waiting for Google sign-in in the browser...")
        opener = open_browser or webbrowser.open
        try:
            opened = bool(opener(url))
        except Exception:
            opened = False
        if not opened:
            raise AuthError("Could not open the browser for Google sign-in.")
        if not server.wait(timeout):
            raise AuthError("Google sign-in timed out. Try again.")
    finally:
        server.close()
    if not server.received:
        raise AuthError("Google sign-in timed out. Try again.")
    query = dict(server.query)
    if not secrets.compare_digest(str(query.get("state") or ""), state):
        raise AuthError("Google sign-in response was not valid "
                        "(state mismatch).")
    error = str(query.get("error") or "")
    if error:
        if error == "access_denied":
            raise AuthError("Google sign-in was cancelled.", error)
        raise AuthError("Google sign-in failed: " + error[:160], error)
    code = str(query.get("code") or "")
    if not code:
        raise AuthError("Google sign-in returned no authorization code.")
    form = {
        "code": code,
        "client_id": client_id,
        "redirect_uri": server.redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": verifier,
    }
    if client_secret:
        form["client_secret"] = client_secret
    obj = _token_request(form, token_endpoint)
    access_token = str(obj.get("access_token") or "")
    if not access_token:
        raise AuthError("Google sign-in returned no access token.")
    try:
        expires_in = int(obj.get("expires_in") or 3600)
    except Exception:
        expires_in = 3600
    tokens = {
        "access_token": access_token,
        "refresh_token": str(obj.get("refresh_token") or ""),
        "expires_at": time.time() + max(10, expires_in - 55),
        "scope": str(obj.get("scope") or ""),
        "token_type": str(obj.get("token_type") or "Bearer"),
        "email": "",
        "name": "",
    }
    info = fetch_userinfo(access_token, userinfo_endpoint)
    tokens["email"] = str(info.get("email") or "")
    tokens["name"] = str(info.get("name") or "")
    if not tokens["email"] and obj.get("id_token"):
        email, name = _email_from_id_token(obj.get("id_token"))
        tokens["email"] = email
        tokens["name"] = tokens["name"] or name
    return tokens


def revoke_token(token, endpoint=None, timeout=8):
    """Best-effort token revocation. Errors are ignored."""
    if not token:
        return False
    endpoint = endpoint or REVOKE_ENDPOINT
    try:
        data = urllib.parse.urlencode({"token": token}).encode("utf-8")
        req = urllib.request.Request(endpoint, data=data, headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": USER_AGENT,
        })
        with urllib.request.urlopen(req, timeout=timeout):
            return True
    except Exception:
        return False


# ── Windows DPAPI encryption ────────────────────────────────────────────────

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.c_void_p)]


_crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.LocalFree.argtypes = [ctypes.c_void_p]
_kernel32.LocalFree.restype = ctypes.c_void_p
_crypt32.CryptProtectData.argtypes = [
    ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(_DATA_BLOB),
    ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
    ctypes.POINTER(_DATA_BLOB)]
_crypt32.CryptProtectData.restype = wintypes.BOOL
_crypt32.CryptUnprotectData.argtypes = [
    ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR),
    ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
    wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
_crypt32.CryptUnprotectData.restype = wintypes.BOOL
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


def _make_blob(data):
    buf = ctypes.create_string_buffer(bytes(data), len(data))
    blob = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.c_void_p))
    return blob, buf


def protect(data, entropy=DPAPI_ENTROPY):
    """Encrypt data for the current Windows user (DPAPI)."""
    data = bytes(data)
    if not data:
        raise AuthError("Nothing to protect.")
    in_blob, _in_buf = _make_blob(data)
    ent_blob, _ent_buf = _make_blob(entropy) if entropy else (None, None)
    out_blob = _DATA_BLOB()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(in_blob), "PersianDictation auth",
        ctypes.byref(ent_blob) if ent_blob is not None else None,
        None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
    if not ok:
        raise AuthError("Windows could not protect the sign-in data "
                        f"(error {ctypes.get_last_error()}).")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        _kernel32.LocalFree(out_blob.pbData)


def unprotect(data, entropy=DPAPI_ENTROPY):
    """Decrypt data that protect() made for the current Windows user."""
    data = bytes(data)
    if not data:
        raise AuthError("Empty sign-in data.")
    in_blob, _in_buf = _make_blob(data)
    ent_blob, _ent_buf = _make_blob(entropy) if entropy else (None, None)
    out_blob = _DATA_BLOB()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None,
        ctypes.byref(ent_blob) if ent_blob is not None else None,
        None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
    if not ok:
        raise AuthError("Windows could not read the sign-in data "
                        f"(error {ctypes.get_last_error()}).")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        _kernel32.LocalFree(out_blob.pbData)


class TokenStore:
    """Encrypted token file in the app data folder."""

    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        if not self.path.is_file():
            return None
        raw = unprotect(self.path.read_bytes())
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None

    def save(self, tokens):
        payload = json.dumps(tokens, ensure_ascii=False).encode("utf-8")
        encrypted = protect(payload)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "wb") as f:
            f.write(encrypted)
        os.replace(str(tmp), str(self.path))

    def clear(self):
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


# ── Account session ─────────────────────────────────────────────────────────

class GoogleAuth:
    """Saved Google session: sign in, sign out, valid access tokens."""

    def __init__(self, data_dir, config=None, store=None, auth_endpoint=None,
                 token_endpoint=None, userinfo_endpoint=None,
                 revoke_endpoint=None, scopes=SCOPES):
        self.data_dir = Path(data_dir)
        self.config = (dict(config) if config is not None
                       else load_client_config(self.data_dir))
        self.store = store or TokenStore(self.data_dir / "auth.dat")
        self.auth_endpoint = auth_endpoint
        self.token_endpoint = token_endpoint
        self.userinfo_endpoint = userinfo_endpoint
        self.revoke_endpoint = revoke_endpoint
        self.scopes = scopes
        self._lock = threading.Lock()
        self.tokens = None
        try:
            self.tokens = self.store.load()
        except Exception:
            self.tokens = None

    @property
    def configured(self):
        return bool(str(self.config.get("client_id") or "").strip())

    @property
    def project_id(self):
        return str(self.config.get("project_id") or "").strip()

    @property
    def email(self):
        return str((self.tokens or {}).get("email") or "")

    @property
    def signed_in(self):
        tokens = self.tokens or {}
        return bool(tokens.get("refresh_token") or tokens.get("access_token"))

    def sign_in(self, timeout=180, open_browser=None, on_status=None):
        if not self.configured:
            raise AuthError("Google sign-in is not configured in this build.")
        tokens = sign_in_flow(
            self.config, self.scopes, timeout, open_browser, on_status,
            self.auth_endpoint, self.token_endpoint, self.userinfo_endpoint)
        with self._lock:
            self.tokens = tokens
            self.store.save(tokens)
        return tokens

    def sign_out(self):
        with self._lock:
            tokens = self.tokens or {}
            self.tokens = None
            try:
                self.store.clear()
            except Exception:
                pass
        revoke_token(tokens.get("refresh_token") or tokens.get("access_token"),
                     self.revoke_endpoint)

    def get_access_token(self, force_refresh=False):
        """Return a valid access token, refreshing it when needed."""
        with self._lock:
            tokens = dict(self.tokens or {})
            if not tokens:
                raise AuthError("Not signed in to Google.", "not_signed_in")
            now = time.time()
            try:
                expires_at = float(tokens.get("expires_at") or 0)
            except Exception:
                expires_at = 0.0
            access = str(tokens.get("access_token") or "")
            if not force_refresh and access and expires_at > now:
                return access
            refresh_token = str(tokens.get("refresh_token") or "")
            if not refresh_token:
                self.tokens = None
                try:
                    self.store.clear()
                except Exception:
                    pass
                raise AuthError("Google sign-in expired. Sign in again.",
                                "invalid_grant")
            form = {
                "client_id": str(self.config.get("client_id") or ""),
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            }
            secret = str(self.config.get("client_secret") or "")
            if secret:
                form["client_secret"] = secret
            try:
                obj = _token_request(form, self.token_endpoint)
            except AuthError as e:
                if e.code == "invalid_grant":
                    self.tokens = None
                    try:
                        self.store.clear()
                    except Exception:
                        pass
                raise
            new_access = str(obj.get("access_token") or "")
            if not new_access:
                raise AuthError("Google sign-in refresh failed.")
            try:
                expires_in = int(obj.get("expires_in") or 3600)
            except Exception:
                expires_in = 3600
            tokens["access_token"] = new_access
            tokens["expires_at"] = time.time() + max(10, expires_in - 55)
            if obj.get("refresh_token"):
                tokens["refresh_token"] = str(obj.get("refresh_token"))
            if obj.get("scope"):
                tokens["scope"] = str(obj.get("scope"))
            self.tokens = tokens
            try:
                self.store.save(tokens)
            except Exception:
                pass
            return new_access
