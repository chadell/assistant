"""A stand-in for Zoom, written from its API docs. It checks requests the way the docs describe."""

import base64
import hashlib
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import unquote, urlencode, urlsplit

from fastapi import FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

CLIENT_ID = "demo-public-client"
Text = Annotated[str, Form()]


def meeting(uuid, number, topic, days_ago, content):
    start = datetime.now(UTC) - timedelta(days=days_ago, hours=1)
    return {"uuid": uuid, "number": number, "topic": topic, "start": start, "content": content}


SAMPLES = [
    meeting("aDYlohsHRtCd4ii1uC2+hA==", 111, "1:1 with Robin", 6,
            "## Summary\nRobin and the host reviewed the hiring plan.\n\n## Next steps\n"
            "- Robin: share the shortlist by Friday\n- I will book the interview room"),
    meeting("/ajXp112QmuoKj4854875==", 111, "1:1 with Robin", 1,
            "## Summary\nThe shortlist is agreed.\n\n## Next steps\n- Robin and I will interview both candidates next week"),
    meeting("x//y+z==", 222, "Website kickoff", 2,
            "## Next steps\n- Ana to draft the sitemap by the end of the month\n- Someone should renew the domain"),
]


def create_fake_zoom(meetings=SAMPLES, page_size=2) -> FastAPI:
    app = FastAPI()
    app.state.meetings, app.state.error = list(meetings), None
    app.state.scope = "meeting:read:list_summaries meeting:read:summary"
    app.state.codes, app.state.access, app.state.refresh, app.state.count = {}, set(), set(), 0

    @app.get("/oauth/authorize")
    def authorize(client_id: str, redirect_uri: str, code_challenge: str, code_challenge_method: str, state: str):
        target = urlsplit(redirect_uri)
        if (client_id, code_challenge_method) != (CLIENT_ID, "S256") or (
            target.scheme, target.hostname, target.path) != ("http", "127.0.0.1", "/zoom/callback"):
            raise HTTPException(400, "Invalid redirect or client")
        app.state.count += 1
        code = f"code-{app.state.count}"
        app.state.codes[code] = (code_challenge, redirect_uri)
        return RedirectResponse(f"{redirect_uri}?{urlencode({'code': code, 'state': state})}", status_code=302)

    @app.post("/oauth/token")
    def token(grant_type: Text, client_id: Text, code: Text = "", redirect_uri: Text = "",
              code_verifier: Text = "", refresh_token: Text = ""):
        if grant_type == "authorization_code":
            digest = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).rstrip(b"=").decode()
            valid = app.state.codes.pop(code, None) == (digest, redirect_uri)
        else:
            valid = refresh_token in app.state.refresh
            app.state.refresh.discard(refresh_token)  # each one works once
        if not valid or client_id != CLIENT_ID:
            return JSONResponse({"reason": "Invalid grant", "error": "invalid_grant"}, 400)
        app.state.count += 1
        access, refresh = f"access-{app.state.count}", f"refresh-{app.state.count}"
        app.state.access.add(access)
        app.state.refresh.add(refresh)
        return {"access_token": access, "refresh_token": refresh, "token_type": "bearer", "expires_in": 3600,
                "scope": app.state.scope}

    @app.post("/oauth/revoke")
    def revoke(token: Text, client_id: Text):
        app.state.access.discard(token)
        return {"status": "success"}

    @app.middleware("http")
    async def api_checks(request: Request, call_next):
        if request.url.path.startswith("/v2/"):
            if request.headers.get("authorization", "").removeprefix("Bearer ") not in app.state.access:
                return JSONResponse({"code": 124, "message": "Invalid access token."}, 401)
            if app.state.error:
                status, body = app.state.error
                return JSONResponse(body, status)
        return await call_next(request)

    @app.get("/v2/users/me/meeting_summaries")
    def summaries(request: Request, time_filter_field: str, next_page_token: str = "0"):
        since = datetime.fromisoformat(request.query_params["from"])
        until = datetime.fromisoformat(request.query_params["to"])
        matching = [m for m in app.state.meetings if since <= m["start"] <= until]
        start = int(next_page_token)
        end = start + page_size
        return {
            "next_page_token": str(end) if end < len(matching) else "",
            "summaries": [
                {"meeting_uuid": m["uuid"], "meeting_id": m["number"], "meeting_topic": m["topic"],
                 "meeting_start_time": m["start"].strftime("%Y-%m-%dT%H:%M:%SZ")}
                for m in matching[start:end]
            ],
        }

    @app.get("/v2/meetings/{uuid:path}/meeting_summary")
    def summary(request: Request, uuid: str):
        # The framework decoded the path once; these need a second, as Zoom requires.
        raw = request.scope["raw_path"].decode().removeprefix("/v2/meetings/").removesuffix("/meeting_summary")
        wanted = unquote(raw)
        if "%" in wanted:
            wanted = unquote(wanted)
        elif wanted.startswith("/") or "//" in wanted:
            return JSONResponse({"code": 300, "message": "Invalid meeting ID."}, 400)
        for m in app.state.meetings:
            if m["uuid"] == wanted:
                return m["content"] if isinstance(m["content"], dict) else {"summary_content": m["content"]}
        return JSONResponse({"code": 3001, "message": f"Meeting does not exist: {wanted}"}, 404)

    return app
