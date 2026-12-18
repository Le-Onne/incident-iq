"""Run the API and dashboard.

    python -m backend.app.api                 # http://localhost:8000, demo mode unless ANTHROPIC_API_KEY is set
    python -m backend.app.api --mode live     # investigations call Claude
    python -m backend.app.api --port 9000 --demo-delay 0.3
"""

from __future__ import annotations

import argparse
import os

from dotenv import load_dotenv

from backend.app.api.app import FRONTEND_DIST, REPO_ROOT


def main(argv: list[str] | None = None) -> int:
    load_dotenv(REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(prog="backend.app.api", description="IncidentIQ API and dashboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--mode", choices=["auto", "demo", "live"], default=None,
                        help="auto (default): Claude if ANTHROPIC_API_KEY is set, otherwise demo")
    parser.add_argument("--demo-delay", type=float, default=None, help="Seconds per demo step (default 0.8)")
    parser.add_argument("--no-preload", action="store_true", help="Start with no sample incident")
    args = parser.parse_args(argv)
    if args.mode:
        os.environ["INCIDENTIQ_MODE"] = args.mode
    if args.demo_delay is not None:
        os.environ["INCIDENTIQ_DEMO_DELAY"] = str(args.demo_delay)
    if args.no_preload:
        os.environ["INCIDENTIQ_PRELOAD"] = "0"

    import uvicorn

    from backend.app.api.app import create_app

    if not (FRONTEND_DIST / "index.html").exists():
        print("Dashboard not built yet: run `npm install` and `npm run build` in frontend/ (API still works).")
    print(f"IncidentIQ: http://{args.host}:{args.port}  (API docs: /docs)")
    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
