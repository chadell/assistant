"""Configuration, read from `.env` in the project folder."""

import os
from dataclasses import dataclass, fields
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    db_path: Path
    user_name: str = ""
    port: int = 8000
    model: str = "claude-opus-5-5"
    api_key: str | None = None
    zoom_client_id: str = ""
    zoom_oauth_url: str = "https://zoom.us/oauth"
    zoom_api_url: str = "https://api.zoom.us/v2"

    def update(self, new: "Config") -> None:
        """Take new settings while running. The port and database only change on restart."""
        for f in fields(self):
            if f.name not in ("port", "db_path"):
                setattr(self, f.name, getattr(new, f.name))


def load_config(root: Path = ROOT) -> Config:
    env = {**os.environ, **dotenv_values(root / ".env")}
    user_name = (env.get("ASSISTANT_USER_NAME") or "").strip()
    port = env.get("ASSISTANT_PORT") or str(Config.port)
    if not (port.isdecimal() and 0 < int(port) < 65536):
        raise ValueError(f"ASSISTANT_PORT must be a number from 1 to 65535, not {port!r}.")
    return Config(
        db_path=root / "data" / "assistant.db",
        user_name="" if user_name == "Your Name" else user_name,  # ignore the example value
        port=int(port),
        model=env.get("ASSISTANT_MODEL") or Config.model,
        api_key=env.get("ANTHROPIC_API_KEY") or None,
        zoom_client_id=(env.get("ZOOM_CLIENT_ID") or "").strip(),
    )
