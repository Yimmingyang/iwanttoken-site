import os
import sys
from pathlib import Path

import msal

try:
    from portal.outlook_graph import (
        GRAPH_AUTHORITY,
        GRAPH_SCOPES,
        EncryptedTokenCache,
        GraphAuthenticationError,
        GraphClient,
    )
except ModuleNotFoundError:
    from outlook_graph import (
        GRAPH_AUTHORITY,
        GRAPH_SCOPES,
        EncryptedTokenCache,
        GraphAuthenticationError,
        GraphClient,
    )


def authorize_mailbox(
    client_id,
    sender_email,
    token_key,
    token_cache_path,
    *,
    app_factory=msal.PublicClientApplication,
    session=None,
    output=print,
):
    cache_path = Path(token_cache_path)
    encrypted_cache = EncryptedTokenCache(cache_path, token_key)
    app = app_factory(
        client_id,
        authority=GRAPH_AUTHORITY,
        token_cache=encrypted_cache.cache,
    )
    flow = app.initiate_device_flow(scopes=list(GRAPH_SCOPES))
    if "user_code" not in flow:
        detail = flow.get("error_description", "Microsoft did not return a device code")
        raise GraphAuthenticationError(detail)

    verification_uri = flow.get("verification_uri") or flow.get("verification_url")
    output(f"Open {verification_uri}")
    output(f"Enter code: {flow['user_code']}")

    result = app.acquire_token_by_device_flow(flow)
    if "access_token" not in result:
        detail = result.get("error_description", "device authorization failed")
        raise GraphAuthenticationError(detail)
    encrypted_cache.save()

    client = GraphClient(
        client_id=client_id,
        sender_email=sender_email,
        token_key=token_key,
        token_cache_path=cache_path,
        msal_app=app,
        token_cache=encrypted_cache.cache,
        session=session,
    )
    profile = client.get_profile()
    expected = sender_email.strip().casefold()
    actual = {
        str(profile.get(field) or "").strip().casefold()
        for field in ("mail", "userPrincipalName")
    }
    if expected not in actual:
        cache_path.unlink(missing_ok=True)
        raise GraphAuthenticationError(
            "Authorized Microsoft mailbox does not match OUTLOOK_SENDER_EMAIL"
        )
    return profile


def main():
    try:
        authorize_mailbox(
            client_id=_environment("OUTLOOK_CLIENT_ID"),
            sender_email=_environment("OUTLOOK_SENDER_EMAIL"),
            token_key=_environment("OUTLOOK_TOKEN_KEY"),
            token_cache_path=_environment("OUTLOOK_TOKEN_CACHE"),
        )
    except (ValueError, GraphAuthenticationError) as exc:
        print(f"Outlook authorization failed: {exc}", file=sys.stderr)
        return 1
    print("Outlook mailbox authorization completed.")
    return 0


def _environment(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"{name} is required")
    return value


if __name__ == "__main__":
    raise SystemExit(main())
