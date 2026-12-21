from __future__ import annotations

import argparse
import os
import secrets
from pathlib import Path

import uvicorn

from .io import read_json
from .server import create_app


def main():
    parser = argparse.ArgumentParser(
        description="Serve the frozen PZT experiment locally; debug by default"
    )
    parser.add_argument("--pool", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--mode", choices=["debug", "experiment"], default="debug")
    parser.add_argument("--governance", type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        parser.error(
            "Local instrument only. External hosting needs a separate reviewed HTTPS deployment."
        )
    args.database.parent.mkdir(parents=True, exist_ok=True)
    token_path = args.database.parent / "admin_token.txt"
    token = os.environ.get("PZT_ADMIN_TOKEN")
    if not token:
        if not token_path.exists():
            fd = os.open(str(token_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(secrets.token_urlsafe(32))
        token = token_path.read_text().strip()
    application = create_app(
        args.pool,
        args.database,
        token,
        mode=args.mode,
        baseline=args.baseline,
        governance=read_json(args.governance) if args.governance else None,
    )
    print(
        f"Participant: http://{args.host}:{args.port}/\nResearcher: http://{args.host}:{args.port}/admin\nLocal researcher key: {token_path}\nMode: {args.mode}; no public deployment",
        flush=True,
    )
    uvicorn.run(application, host=args.host, port=args.port, access_log=False)


if __name__ == "__main__":
    main()
