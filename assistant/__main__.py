import argparse
from pathlib import Path

import uvicorn

from .config import load_config
from .web import create_app


def build_app():
    return create_app(load_config())


def main() -> None:
    parser = argparse.ArgumentParser(prog="assistant", description="Meeting notes in, TODOs out.")
    parser.add_argument("--dev", action="store_true", help="restart automatically when the code changes")
    args = parser.parse_args()
    try:
        config = load_config()
    except ValueError as e:
        raise SystemExit(f"Error in .env: {e}") from None
    # Loopback only: there is no login, so this must never listen on the network.
    address = {"host": "127.0.0.1", "port": config.port}
    if args.dev:
        here = str(Path(__file__).parent)
        uvicorn.run("assistant.__main__:build_app", factory=True, reload=True, reload_dirs=[here], **address)
    else:
        uvicorn.run(create_app(config), **address)


if __name__ == "__main__":
    main()
