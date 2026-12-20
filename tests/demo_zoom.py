"""Try Zoom sync without a Zoom account: python -m tests.demo_zoom"""

import tempfile
import threading
from dataclasses import replace
from pathlib import Path

import uvicorn

from assistant.config import load_config
from assistant.web import create_app

from .fake_zoom import CLIENT_ID, create_fake_zoom

APP_PORT, ZOOM_PORT = 8790, 8791


def main() -> None:
    fake = uvicorn.Server(uvicorn.Config(create_fake_zoom(), host="127.0.0.1", port=ZOOM_PORT, log_level="warning"))
    threading.Thread(target=fake.run, daemon=True).start()
    with tempfile.TemporaryDirectory() as folder:
        base = f"http://127.0.0.1:{ZOOM_PORT}"

        def load():
            return replace(
                load_config(), db_path=Path(folder) / "demo.db", port=APP_PORT, zoom_client_id=CLIENT_ID,
                zoom_oauth_url=f"{base}/oauth", zoom_api_url=f"{base}/v2",
            )

        print(f"Demo with a simulated Zoom: http://127.0.0.1:{APP_PORT}/settings/zoom (data is deleted when you stop it)")
        uvicorn.run(create_app(load(), load), host="127.0.0.1", port=APP_PORT, log_level="warning")


if __name__ == "__main__":
    main()
