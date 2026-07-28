import json
import os
import stat
from pathlib import Path
from unittest.mock import Mock

import pytest
from cryptography.fernet import Fernet

from portal.outlook_graph import (
    GRAPH_SCOPES,
    EncryptedTokenCache,
    GraphAuthenticationError,
    GraphClient,
    GraphRateLimitError,
)
from portal.outlook_auth import authorize_mailbox, main as outlook_auth_main


class FakeResponse:
    def __init__(self, status_code=200, payload=None, headers=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("response has no JSON")
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)


class FakeSerializableCache:
    def __init__(self, serialized=""):
        self.serialized = serialized
        self.has_state_changed = False

    def serialize(self):
        return self.serialized

    def deserialize(self, serialized):
        self.serialized = serialized
        self.has_state_changed = False


class FakeMsalApp:
    def __init__(self, silent_results, accounts=None):
        self.silent_results = list(silent_results)
        self.accounts = accounts or [{"username": "sender@example.com"}]
        self.silent_calls = []

    def get_accounts(self, username=None):
        if username:
            return [
                account
                for account in self.accounts
                if account.get("username", "").casefold() == username.casefold()
            ]
        return list(self.accounts)

    def acquire_token_silent(self, scopes, account, force_refresh=False):
        self.silent_calls.append(
            {
                "scopes": list(scopes),
                "account": account,
                "force_refresh": force_refresh,
            }
        )
        return self.silent_results.pop(0)


def test_graph_scopes_are_exactly_the_approved_delegated_scopes():
    assert GRAPH_SCOPES == (
        "Mail.Send",
        "Mail.ReadWrite",
        "User.Read",
    )


def test_encrypted_cache_never_writes_plain_tokens(tmp_path):
    cache_path = tmp_path / "outlook-token-cache.enc"
    key = Fernet.generate_key()
    token_cache = FakeSerializableCache(
        json.dumps(
            {
                "AccessToken": {"secret": "plain-access-token"},
                "RefreshToken": {"secret": "plain-refresh-token"},
            }
        )
    )
    cache = EncryptedTokenCache(cache_path, key, token_cache=token_cache)

    cache.save()

    raw = cache_path.read_bytes()
    assert b"plain-access-token" not in raw
    assert b"plain-refresh-token" not in raw
    assert Fernet(key).decrypt(raw).decode() == token_cache.serialized
    if os.name != "nt":
        assert stat.S_IMODE(cache_path.stat().st_mode) == 0o600


def test_encrypted_cache_loads_existing_serialized_state(tmp_path):
    cache_path = tmp_path / "outlook-token-cache.enc"
    key = Fernet.generate_key()
    serialized = '{"AccessToken":{"credential_type":"AccessToken"}}'
    cache_path.write_bytes(Fernet(key).encrypt(serialized.encode()))
    token_cache = FakeSerializableCache()

    EncryptedTokenCache(cache_path, key, token_cache=token_cache)

    assert token_cache.serialized == serialized


def test_client_uses_silent_token_acquisition():
    app = FakeMsalApp([{"access_token": "silent-token"}])
    session = FakeSession([FakeResponse(payload={"id": "message-1"})])
    client = GraphClient(
        client_id="client-id",
        sender_email="sender@example.com",
        token_key=Fernet.generate_key(),
        token_cache_path=Path("unused.enc"),
        msal_app=app,
        token_cache=FakeSerializableCache(),
        session=session,
    )

    message = client.get_message("message-1")

    assert message["id"] == "message-1"
    assert app.silent_calls == [
        {
            "scopes": list(GRAPH_SCOPES),
            "account": {"username": "sender@example.com"},
            "force_refresh": False,
        }
    ]
    assert session.calls[0][2]["headers"]["Authorization"] == "Bearer silent-token"


def test_401_forces_silent_refresh_and_retries_once():
    app = FakeMsalApp(
        [
            {"access_token": "stale-token"},
            {"access_token": "fresh-token"},
        ]
    )
    session = FakeSession(
        [
            FakeResponse(status_code=401, payload={"error": {"code": "InvalidToken"}}),
            FakeResponse(payload={"id": "message-1"}),
        ]
    )
    client = GraphClient(
        client_id="client-id",
        sender_email="sender@example.com",
        token_key=Fernet.generate_key(),
        token_cache_path=Path("unused.enc"),
        msal_app=app,
        token_cache=FakeSerializableCache(),
        session=session,
    )

    assert client.get_message("message-1")["id"] == "message-1"
    assert [call["force_refresh"] for call in app.silent_calls] == [False, True]
    assert len(session.calls) == 2
    assert session.calls[1][2]["headers"]["Authorization"] == "Bearer fresh-token"


def test_second_401_fails_closed():
    app = FakeMsalApp(
        [
            {"access_token": "stale-token"},
            {"access_token": "still-invalid"},
        ]
    )
    session = FakeSession(
        [
            FakeResponse(status_code=401, payload={"error": {"code": "InvalidToken"}}),
            FakeResponse(status_code=401, payload={"error": {"code": "InvalidToken"}}),
        ]
    )
    client = GraphClient(
        client_id="client-id",
        sender_email="sender@example.com",
        token_key=Fernet.generate_key(),
        token_cache_path=Path("unused.enc"),
        msal_app=app,
        token_cache=FakeSerializableCache(),
        session=session,
    )

    with pytest.raises(GraphAuthenticationError):
        client.get_message("message-1")

    assert len(session.calls) == 2


def test_429_honors_retry_after_once(monkeypatch):
    sleep = Mock()
    monkeypatch.setattr("portal.outlook_graph.time.sleep", sleep)
    app = FakeMsalApp([{"access_token": "token"}])
    session = FakeSession(
        [
            FakeResponse(
                status_code=429,
                payload={"error": {"code": "TooManyRequests"}},
                headers={"Retry-After": "2"},
            ),
            FakeResponse(payload={"id": "message-1"}),
        ]
    )
    client = GraphClient(
        client_id="client-id",
        sender_email="sender@example.com",
        token_key=Fernet.generate_key(),
        token_cache_path=Path("unused.enc"),
        msal_app=app,
        token_cache=FakeSerializableCache(),
        session=session,
    )

    assert client.get_message("message-1")["id"] == "message-1"
    sleep.assert_called_once_with(2.0)
    assert len(session.calls) == 2


def test_second_429_fails_closed(monkeypatch):
    monkeypatch.setattr("portal.outlook_graph.time.sleep", Mock())
    app = FakeMsalApp([{"access_token": "token"}])
    session = FakeSession(
        [
            FakeResponse(status_code=429, headers={"Retry-After": "0"}),
            FakeResponse(status_code=429, headers={"Retry-After": "0"}),
        ]
    )
    client = GraphClient(
        client_id="client-id",
        sender_email="sender@example.com",
        token_key=Fernet.generate_key(),
        token_cache_path=Path("unused.enc"),
        msal_app=app,
        token_cache=FakeSerializableCache(),
        session=session,
    )

    with pytest.raises(GraphRateLimitError):
        client.get_message("message-1")

    assert len(session.calls) == 2


def test_create_draft_is_text_only_by_default_and_supports_headers():
    app = FakeMsalApp([{"access_token": "token"}])
    session = FakeSession([FakeResponse(payload={"id": "draft-1"})])
    client = GraphClient(
        client_id="client-id",
        sender_email="sender@example.com",
        token_key=Fernet.generate_key(),
        token_cache_path=Path("unused.enc"),
        msal_app=app,
        token_cache=FakeSerializableCache(),
        session=session,
    )

    draft = client.create_draft(
        "prospect@example.com",
        "Subject",
        "Plain body",
        headers={"X-IWantToken-Campaign": "b2b-2026"},
    )

    assert draft["id"] == "draft-1"
    payload = session.calls[0][2]["json"]
    assert payload["body"] == {"contentType": "Text", "content": "Plain body"}
    assert payload["toRecipients"][0]["emailAddress"]["address"] == "prospect@example.com"
    assert payload["internetMessageHeaders"] == [
        {"name": "X-IWantToken-Campaign", "value": "b2b-2026"}
    ]


def test_graph_mail_methods_use_only_the_signed_in_mailbox():
    app = FakeMsalApp(
        [
            {"access_token": "token-1"},
            {"access_token": "token-2"},
            {"access_token": "token-3"},
            {"access_token": "token-4"},
        ]
    )
    session = FakeSession(
        [
            FakeResponse(status_code=202, payload={}),
            FakeResponse(payload={"value": [{"id": "inbox-1"}]}),
            FakeResponse(status_code=202, payload={}),
            FakeResponse(payload={"id": "message-1"}),
        ]
    )
    client = GraphClient(
        client_id="client-id",
        sender_email="sender@example.com",
        token_key=Fernet.generate_key(),
        token_cache_path=Path("unused.enc"),
        msal_app=app,
        token_cache=FakeSerializableCache(),
        session=session,
    )

    client.send_draft("draft-1")
    inbox = client.list_inbox_since("2026-07-28T00:00:00Z", top=25)
    client.reply("message-1", "Thanks")
    client.get_message("message-1")

    assert inbox == [{"id": "inbox-1"}]
    urls = [call[1] for call in session.calls]
    assert urls[0].endswith("/me/messages/draft-1/send")
    assert "/me/mailFolders/inbox/messages?" in urls[1]
    assert urls[2].endswith("/me/messages/message-1/reply")
    assert urls[3].endswith("/me/messages/message-1")
    assert all("/users/" not in url for url in urls)


def test_client_requires_all_production_environment_variables(monkeypatch):
    for name in (
        "OUTLOOK_CLIENT_ID",
        "OUTLOOK_SENDER_EMAIL",
        "OUTLOOK_TOKEN_KEY",
        "OUTLOOK_TOKEN_CACHE",
    ):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(ValueError, match="OUTLOOK_CLIENT_ID"):
        GraphClient.from_env()


class FakeDeviceFlowApp(FakeMsalApp):
    def __init__(self, token_cache, mailbox="sender@example.com"):
        super().__init__([{"access_token": "silent-token"}])
        self.token_cache = token_cache
        self.mailbox = mailbox
        self.device_scopes = None
        self.completed_flow = None

    def initiate_device_flow(self, scopes):
        self.device_scopes = list(scopes)
        return {
            "user_code": "ABCD-EFGH",
            "verification_uri": "https://microsoft.com/devicelogin",
        }

    def acquire_token_by_device_flow(self, flow):
        self.completed_flow = flow
        self.token_cache.serialized = json.dumps(
            {
                "AccessToken": {"secret": "plain-access-token"},
                "RefreshToken": {"secret": "plain-refresh-token"},
            }
        )
        self.token_cache.has_state_changed = True
        return {"access_token": "device-token"}


def test_device_authorization_prints_code_verifies_me_and_encrypts_cache(tmp_path):
    cache_path = tmp_path / "outlook-token-cache.enc"
    key = Fernet.generate_key()
    output = []
    created = {}

    def app_factory(client_id, authority, token_cache):
        created["client_id"] = client_id
        created["authority"] = authority
        created["app"] = FakeDeviceFlowApp(token_cache)
        return created["app"]

    session = FakeSession(
        [
            FakeResponse(
                payload={
                    "mail": "sender@example.com",
                    "userPrincipalName": "sender@example.com",
                }
            )
        ]
    )

    profile = authorize_mailbox(
        client_id="client-id",
        sender_email="sender@example.com",
        token_key=key,
        token_cache_path=cache_path,
        app_factory=app_factory,
        session=session,
        output=output.append,
    )

    assert profile["mail"] == "sender@example.com"
    assert output == [
        "Open https://microsoft.com/devicelogin",
        "Enter code: ABCD-EFGH",
    ]
    assert created["app"].device_scopes == list(GRAPH_SCOPES)
    assert created["app"].completed_flow["user_code"] == "ABCD-EFGH"
    raw = cache_path.read_bytes()
    assert b"plain-access-token" not in raw
    assert b"plain-refresh-token" not in raw


def test_device_authorization_removes_cache_when_me_does_not_match(tmp_path):
    cache_path = tmp_path / "outlook-token-cache.enc"
    key = Fernet.generate_key()

    def app_factory(client_id, authority, token_cache):
        return FakeDeviceFlowApp(token_cache)

    session = FakeSession(
        [
            FakeResponse(
                payload={
                    "mail": "wrong@example.com",
                    "userPrincipalName": "wrong@example.com",
                }
            )
        ]
    )

    with pytest.raises(GraphAuthenticationError, match="does not match"):
        authorize_mailbox(
            client_id="client-id",
            sender_email="sender@example.com",
            token_key=key,
            token_cache_path=cache_path,
            app_factory=app_factory,
            session=session,
            output=lambda _: None,
        )

    assert not cache_path.exists()


def test_outlook_auth_main_exits_nonzero_without_configuration(monkeypatch):
    for name in (
        "OUTLOOK_CLIENT_ID",
        "OUTLOOK_SENDER_EMAIL",
        "OUTLOOK_TOKEN_KEY",
        "OUTLOOK_TOKEN_CACHE",
    ):
        monkeypatch.delenv(name, raising=False)

    assert outlook_auth_main() == 1
