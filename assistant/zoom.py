"""Zoom sign-in (OAuth with PKCE, so no client secret) and the meeting summary API.

Zoom only offers summaries of meetings the user hosted, on a paid plan.
Docs: https://developers.zoom.us/docs/integrations/PKCE/ and
https://developers.zoom.us/docs/api/meetings/#tag/summaries
"""

import base64
import hashlib
import json
import os
import secrets
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlencode

import httpx2

from .config import Config

_token_lock = threading.Lock()

# The permissions we need, each with the older name that some Zoom apps still use.
SCOPES = {"meeting:read:list_summaries": "meeting_summary:read", "meeting:read:summary": "meeting_summary:read"}


class ZoomError(Exception):
    """A Zoom request failed; the message is safe to show to the user."""


def http_client() -> httpx2.Client:
    return httpx2.Client(timeout=30)


def _request(method: str, url: str, **kwargs) -> dict:
    try:
        with http_client() as client:
            response = client.request(method, url, **kwargs)
    except httpx2.HTTPError as e:
        raise ZoomError("Could not reach Zoom. Check your connection.") from e
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.is_success and isinstance(body, dict):
        return body
    raise ZoomError(_explain(response.status_code, body if isinstance(body, dict) else {}))


def _explain(status: int, body: dict) -> str:
    code = body.get("code")
    detail = body.get("message") or body.get("reason") or body.get("error") or "no details"
    if status == 400 and code == 200:
        return "Zoom only offers meeting summaries through its API on paid plans."
    if code == 2305:
        return f"Your Zoom account settings block access to summaries: {detail}"
    if status == 429:
        return "Zoom's rate limit was reached. Sync again later."
    return f"Zoom error {status}: {detail}"


class Zoom:
    def __init__(self, config: Config):
        self.config = config
        self.token_path = config.db_path.with_name("zoom-token.json")
        self._pending: dict[str, str] = {}  # state -> code verifier, for sign-ins in progress

    # --- sign-in ---

    @property
    def configured(self) -> bool:
        return bool(self.config.zoom_client_id)

    @property
    def connected(self) -> bool:
        # A sign-in belongs to one Zoom app, so it is no use after changing ZOOM_CLIENT_ID.
        token = self._read_token()
        return self.configured and bool(token) and token.get("client_id") == self.config.zoom_client_id

    def _read_token(self) -> dict | None:
        try:
            return json.loads(self.token_path.read_text())
        except (OSError, ValueError):
            return None

    @property
    def redirect_uri(self) -> str:
        # Zoom ignores the port when matching, but requires 127.0.0.1 rather than localhost.
        return f"http://127.0.0.1:{self.config.port}/zoom/callback"

    def authorize_url(self) -> str:
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        self._pending = {state: verifier}
        digest = hashlib.sha256(verifier.encode()).digest()
        return f"{self.config.zoom_oauth_url}/authorize?" + urlencode(
            {
                "response_type": "code",
                "client_id": self.config.zoom_client_id,
                "redirect_uri": self.redirect_uri,
                "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
                "code_challenge_method": "S256",
                "state": state,
            }
        )

    def finish_sign_in(self, code: str, state: str) -> None:
        verifier = self._pending.pop(state, None)
        if verifier is None:
            raise ZoomError("This sign-in has expired. Connect again.")
        with _token_lock:
            self._fetch_token(
                grant_type="authorization_code", code=code, redirect_uri=self.redirect_uri, code_verifier=verifier
            )

    def disconnect(self) -> None:
        with _token_lock:
            if token := self._read_token():
                data = {"token": token["access_token"], "client_id": self.config.zoom_client_id}
                try:
                    _request("POST", f"{self.config.zoom_oauth_url}/revoke", data=data)
                except ZoomError:
                    pass  # Forget the token here even if Zoom cannot be told.
            self.token_path.unlink(missing_ok=True)

    def _fetch_token(self, **params) -> dict:
        data = {**params, "client_id": self.config.zoom_client_id}
        body = _request("POST", f"{self.config.zoom_oauth_url}/token", data=data)
        token = {
            "access_token": body["access_token"],
            "refresh_token": body["refresh_token"],
            "expires_at": time.time() + body["expires_in"],
            "client_id": self.config.zoom_client_id,
            "scope": body.get("scope", ""),
        }
        # Each refresh token works once, so never leave a half-written file behind.
        temporary = self.token_path.with_suffix(".tmp")
        temporary.unlink(missing_ok=True)
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(token, f)
        temporary.replace(self.token_path)
        return token

    def _access_token(self) -> str:
        with _token_lock:
            token = self._read_token()
            if token is None:
                raise ZoomError("Zoom is not connected.")
            if token["expires_at"] < time.time() + 60:
                try:
                    token = self._fetch_token(grant_type="refresh_token", refresh_token=token["refresh_token"])
                except ZoomError as e:
                    raise ZoomError(f"Could not renew the Zoom sign-in. If this persists, connect again. ({e})") from e
            return token["access_token"]

    # --- summaries ---

    def check(self) -> None:
        """Make a small real request. Raises ZoomError if syncing would not work."""
        self._access_token()
        granted = ((self._read_token() or {}).get("scope") or "").split()
        missing = [new for new, old in SCOPES.items() if granted and new not in granted and old not in granted]
        if missing:
            raise ZoomError(f"The Zoom app is missing the scope {' and '.join(missing)}. Add it in Zoom, then connect again.")
        for _ in self.list_summaries(datetime.now(UTC) - timedelta(days=1)):
            break

    def _get(self, path: str, **params) -> dict:
        headers = {"Authorization": f"Bearer {self._access_token()}"}
        return _request("GET", f"{self.config.zoom_api_url}{path}", params=params or None, headers=headers)

    def list_summaries(self, since: datetime) -> Iterator[dict]:
        """Summaries created since then, for meetings hosted by the user."""
        params = {
            "from": since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "to": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "time_filter_field": "summary_created_time",
            "page_size": 100,
        }
        while True:
            page = self._get("/users/me/meeting_summaries", **params)
            yield from page.get("summaries", [])
            if not page.get("next_page_token"):
                return
            params["next_page_token"] = page["next_page_token"]

    def get_summary(self, uuid: str) -> str:
        """The summary as Markdown, or an empty string if it has no content."""
        encoded = quote(uuid, safe="")
        if uuid.startswith("/") or "//" in uuid:
            encoded = quote(encoded, safe="")  # Zoom requires double encoding for these
        body = self._get(f"/meetings/{encoded}/meeting_summary")
        return (body.get("summary_content") or _legacy_content(body)).strip()


def _legacy_content(body: dict) -> str:
    """Build the text from the fields that `summary_content` replaced."""
    parts = [body.get("summary_overview") or ""]
    parts += [f"## {d.get('label', '')}\n{d.get('summary', '')}" for d in body.get("summary_details") or []]
    if steps := body.get("next_steps"):
        parts.append("## Next steps\n" + "\n".join(f"- {s}" for s in steps))
    return "\n\n".join(p for p in parts if p)
