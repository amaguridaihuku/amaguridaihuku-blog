"""WebAuthn for the local editor. Credential records live outside the blog repository."""

import json
import os
import secrets
import sys
import tempfile
import time
from http.cookies import CookieError, SimpleCookie
from pathlib import Path

DEPS = Path(__file__).with_name(".passkey-deps")
if DEPS.is_dir():
    sys.path.insert(0, str(DEPS))

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

STATE_PATH = Path.home() / "Library/Application Support/Amaguri Daifuku/passkey.json"
COOKIE = "__Host-amaguri-admin"
SESSION_SECONDS = 12 * 60 * 60
CHALLENGE_SECONDS = 180


class AuthError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Passkeys:
    def __init__(self, origin, state_path=STATE_PATH):
        self.origin = origin
        self.state_path = state_path
        try:
            self.record = json.loads(state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.record = None
        else:
            # A damaged record must never turn off authentication.
            if not isinstance(self.record["active"], bool):
                raise ValueError("Invalid passkey state")
            for field in ("id", "public_key"):
                if not base64url_to_bytes(self.record[field]):
                    raise ValueError("Invalid passkey record")
            if not isinstance(self.record["sign_count"], int):
                raise ValueError("Invalid passkey counter")
        self.setup_code = None if self.active else secrets.token_urlsafe(12)
        self.ceremonies = {}
        self.sessions = {}

    @property
    def active(self):
        return self.record is not None and self.record["active"]

    @property
    def stage(self):
        if self.active:
            return "active"
        return "verify" if self.record else "setup"

    def _save(self, record):
        self.state_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", dir=self.state_path.parent, encoding="utf-8", delete=False
        ) as output:
            temp_path = Path(output.name)
            try:
                json.dump(record, output)
                output.flush()
                os.fsync(output.fileno())
                os.replace(temp_path, self.state_path)
            finally:
                temp_path.unlink(missing_ok=True)
        self.record = record

    def _begin(self, kind, options):
        now = time.monotonic()
        self.ceremonies = {
            key: value for key, value in self.ceremonies.items() if value[2] > now
        }
        if len(self.ceremonies) >= 32:
            self.ceremonies.pop(next(iter(self.ceremonies)))
        request_id = secrets.token_urlsafe(24)
        self.ceremonies[request_id] = (kind, options.challenge, now + CHALLENGE_SECONDS)
        return {"id": request_id, "options": json.loads(options_to_json(options))}

    def _challenge(self, kind, data):
        request_id = data.get("id")
        ceremony = self.ceremonies.pop(request_id, None) if isinstance(request_id, str) else None
        if not ceremony or ceremony[0] != kind or ceremony[2] <= time.monotonic():
            raise AuthError("認証の有効時間が切れました。もう一度お試しください。")
        return ceremony[1]

    def register_options(self, data):
        code = data.get("code")
        if (
            self.active or not self.setup_code or not isinstance(code, str)
            or not secrets.compare_digest(code.strip().encode(), self.setup_code.encode())
        ):
            raise AuthError("設定コードを確認してください。", 403)
        return self._begin("register", generate_registration_options(
            rp_id="localhost",
            rp_name="甘栗大福 管理画面",
            user_name="amaguri-admin",
            user_display_name="甘栗大福 管理者",
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
        ))

    def register(self, data):
        if self.active:
            raise AuthError("この管理画面は設定済みです。", 403)
        challenge = self._challenge("register", data)
        result = verify_registration_response(
            credential=data.get("credential"),
            expected_challenge=challenge,
            expected_rp_id="localhost",
            expected_origin=self.origin,
            require_user_verification=True,
        )
        self._save({
            "id": bytes_to_base64url(result.credential_id),
            "public_key": bytes_to_base64url(result.credential_public_key),
            "sign_count": result.sign_count,
            "active": False,
        })
        self.ceremonies.clear()

    def login_options(self):
        if self.record is None:
            raise AuthError("先にパスキーを登録してください。", 409)
        return self._begin("login", generate_authentication_options(
            rp_id="localhost",
            allow_credentials=[PublicKeyCredentialDescriptor(
                id=base64url_to_bytes(self.record["id"]),
            )],
            user_verification=UserVerificationRequirement.REQUIRED,
        ))

    def login(self, data):
        if self.record is None:
            raise AuthError("先にパスキーを登録してください。", 409)
        challenge = self._challenge("login", data)
        result = verify_authentication_response(
            credential=data.get("credential"),
            expected_challenge=challenge,
            expected_rp_id="localhost",
            expected_origin=self.origin,
            credential_public_key=base64url_to_bytes(self.record["public_key"]),
            credential_current_sign_count=self.record["sign_count"],
            require_user_verification=True,
        )
        if bytes_to_base64url(result.credential_id) != self.record["id"]:
            raise AuthError("登録したパスキーを選んでください。", 403)
        record = dict(self.record, sign_count=result.new_sign_count, active=True)
        if record != self.record:
            self._save(record)
        self.setup_code = None
        now = time.monotonic()
        self.sessions = {key: end for key, end in self.sessions.items() if end > now}
        token = secrets.token_urlsafe(32)
        self.sessions[token] = now + SESSION_SECONDS
        return self._cookie(token, SESSION_SECONDS)

    def _session_token(self, cookies):
        try:
            cookie = SimpleCookie(cookies).get(COOKIE)
        except CookieError:
            return ""
        return cookie.value if cookie else ""

    def authenticated(self, cookies):
        return self.sessions.get(self._session_token(cookies), 0) > time.monotonic()

    def logout(self, cookies):
        self.sessions.pop(self._session_token(cookies), None)
        return self._cookie("", 0)

    @staticmethod
    def _cookie(token, lifetime):
        return f"{COOKIE}={token}; Path=/; Max-Age={lifetime}; HttpOnly; Secure; SameSite=Strict"
