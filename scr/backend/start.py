"""Hosted ASGI entry point. Supply secrets through the hosting environment."""
import os

import uvicorn


if __name__ == "__main__":
    if os.environ.get("APP_ENV") not in ("staging", "production"):
        raise SystemExit("Set APP_ENV to staging or production")
    port = int(os.environ.get("PORT", "8000"))
    if not 1 <= port <= 65535:
        raise SystemExit("Invalid PORT")
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, access_log=False,
                proxy_headers=True, forwarded_allow_ips=os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1"))
