import email.utils
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

import msal
import requests
from cryptography.fernet import Fernet, InvalidToken


GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
GRAPH_AUTHORITY = "https://login.microsoftonline.com/consumers"
GRAPH_SCOPES = ("Mail.Send", "Mail.ReadWrite", "User.Read")


class GraphError(RuntimeError):
    pass


class GraphAuthenticationError(GraphError):
    pass


class GraphRateLimitError(GraphError):
    pass


class EncryptedTokenCache:
    def __init__(self, path, key, token_cache=None):
        self.path = Path(path)
        self.fernet = Fernet(_as_bytes(key))
        self.cache = token_cache or msal.SerializableTokenCache()
        self.load()

    def load(self):
        if not self.path.exists():
            return
        try:
            serialized = self.fernet.decrypt(self.path.read_bytes()).decode("utf-8")
        except (InvalidToken, UnicodeDecodeError) as exc:
            raise GraphAuthenticationError("Outlook token cache cannot be decrypted") from exc
        self.cache.deserialize(serialized)

    def save(self):
        encrypted = self.fernet.encrypt(self.cache.serialize().encode("utf-8"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            descriptor, temp_name = tempfile.mkstemp(
                prefix=f".{self.path.name}.",
                dir=self.path.parent,
            )
            temp_path = Path(temp_name)
            os.chmod(temp_path, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(encrypted)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
            os.chmod(self.path, 0o600)
        finally:
            if temp_path and temp_path.exists():
                temp_path.unlink()
        self.cache.has_state_changed = False

    def save_if_changed(self):
        if self.cache.has_state_changed:
            self.save()


class GraphClient:
    def __init__(
        self,
        client_id,
        sender_email,
        token_key,
        token_cache_path,
        *,
        msal_app=None,
        token_cache=None,
        session=None,
    ):
        self.client_id = _required("OUTLOOK_CLIENT_ID", client_id)
        self.sender_email = _required("OUTLOOK_SENDER_EMAIL", sender_email).casefold()
        self.encrypted_cache = EncryptedTokenCache(
            token_cache_path,
            _required("OUTLOOK_TOKEN_KEY", token_key),
            token_cache=token_cache,
        )
        self.app = msal_app or msal.PublicClientApplication(
            self.client_id,
            authority=GRAPH_AUTHORITY,
            token_cache=self.encrypted_cache.cache,
        )
        self.session = session or requests.Session()

    @classmethod
    def from_env(cls, **kwargs):
        values = {}
        for name in (
            "OUTLOOK_CLIENT_ID",
            "OUTLOOK_SENDER_EMAIL",
            "OUTLOOK_TOKEN_KEY",
            "OUTLOOK_TOKEN_CACHE",
        ):
            values[name] = _required(name, os.environ.get(name))
        return cls(
            client_id=values["OUTLOOK_CLIENT_ID"],
            sender_email=values["OUTLOOK_SENDER_EMAIL"],
            token_key=values["OUTLOOK_TOKEN_KEY"],
            token_cache_path=values["OUTLOOK_TOKEN_CACHE"],
            **kwargs,
        )

    def acquire_token(self, *, force_refresh=False):
        accounts = self.app.get_accounts(username=self.sender_email)
        if not accounts:
            raise GraphAuthenticationError(
                "Outlook is not authorized; run portal/outlook_auth.py first"
            )
        result = self.app.acquire_token_silent(
            scopes=list(GRAPH_SCOPES),
            account=accounts[0],
            force_refresh=force_refresh,
        )
        self.encrypted_cache.save_if_changed()
        if not result or "access_token" not in result:
            detail = (result or {}).get("error_description", "silent token acquisition failed")
            raise GraphAuthenticationError(detail)
        return result["access_token"]

    def create_draft(
        self,
        to_email,
        subject,
        text_body,
        html_body="",
        headers=None,
    ):
        body = {
            "contentType": "HTML" if html_body else "Text",
            "content": html_body or text_body,
        }
        payload = {
            "subject": subject,
            "body": body,
            "toRecipients": [{"emailAddress": {"address": to_email}}],
        }
        if headers:
            payload["internetMessageHeaders"] = [
                {"name": name, "value": value} for name, value in headers.items()
            ]
        return self._request("POST", "/me/messages", json=payload)

    def send_draft(self, message_id):
        self._request("POST", f"/me/messages/{message_id}/send")

    def get_message(self, message_id):
        return self._request("GET", f"/me/messages/{message_id}")

    def list_inbox_since(self, received_after, top=50):
        top = max(1, min(int(top), 100))
        query = urlencode(
            {
                "$filter": f"receivedDateTime ge {received_after}",
                "$orderby": "receivedDateTime asc",
                "$top": top,
            }
        )
        result = self._request("GET", f"/me/mailFolders/inbox/messages?{query}")
        return result.get("value", [])

    def reply(self, message_id, comment):
        self._request(
            "POST",
            f"/me/messages/{message_id}/reply",
            json={"comment": comment},
        )

    def get_profile(self):
        return self._request("GET", "/me")

    def _request(self, method, path, **kwargs):
        token = self.acquire_token()
        retried_auth = False
        retried_rate_limit = False
        request_headers = dict(kwargs.pop("headers", {}))
        while True:
            headers = dict(request_headers)
            headers["Authorization"] = f"Bearer {token}"
            headers.setdefault("Accept", "application/json")
            response = self.session.request(
                method,
                f"{GRAPH_BASE_URL}{path}",
                headers=headers,
                timeout=30,
                **kwargs,
            )
            if response.status_code == 401:
                if retried_auth:
                    raise GraphAuthenticationError("Microsoft Graph rejected refreshed token")
                retried_auth = True
                token = self.acquire_token(force_refresh=True)
                continue
            if response.status_code == 429:
                if retried_rate_limit:
                    raise GraphRateLimitError("Microsoft Graph rate limit persisted")
                retried_rate_limit = True
                time.sleep(_retry_after_seconds(response.headers.get("Retry-After")))
                continue
            if 200 <= response.status_code < 300:
                if response.status_code == 204:
                    return {}
                try:
                    return response.json()
                except ValueError:
                    return {}
            raise GraphError(_graph_error_message(response))


def _as_bytes(value):
    return value if isinstance(value, bytes) else str(value).encode("ascii")


def _required(name, value):
    if isinstance(value, bytes):
        if not value:
            raise ValueError(f"{name} is required")
        return value
    value = str(value or "").strip()
    if not value:
        raise ValueError(f"{name} is required")
    return value


def _retry_after_seconds(value):
    if value is None:
        return 1.0
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        try:
            retry_at = email.utils.parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError):
            return 1.0


def _graph_error_message(response):
    try:
        payload = response.json()
        error = payload.get("error", {})
        detail = error.get("message") or error.get("code")
    except (ValueError, AttributeError):
        detail = None
    return detail or response.text or f"Microsoft Graph returned HTTP {response.status_code}"
