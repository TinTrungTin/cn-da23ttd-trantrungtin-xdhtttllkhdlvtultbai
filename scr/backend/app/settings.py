import re
from sqlalchemy.engine import make_url


def read_settings(env):
    mode = env.get("APP_ENV", "development")
    if mode not in ("production", "staging", "development", "test"):
        raise RuntimeError("Invalid APP_ENV")
    prod = mode in ("production", "staging")
    raw = env.get("DATABASE_URL")
    if not raw and not prod:
        raw = "mysql+pymysql://localhost/travel_planner"
    try:
        url = make_url(raw)
        _ = url.port
    except Exception:
        raise RuntimeError("Invalid DATABASE_URL") from None

    origins = [o.strip() for o in env.get("CORS_ORIGINS", "").split(",") if o.strip()]
    if prod:
        password = url.password or ""
        if (url.drivername != "mysql+pymysql" or not url.host or not url.database
                or not url.username or url.username.strip().lower() == "root"
                or url.query or len(password.strip()) < 16 or len(set(password)) < 8
                or "change_me" in password.lower()):
            raise RuntimeError("Invalid production DATABASE_URL")
        secret = env.get("JWT_SECRET_KEY", "").strip()
        if (len(secret) < 32 or len(set(secret)) < 16 or secret == password
                or "change_me" in secret.lower() or secret == env.get("GEMINI_API_KEY")):
            raise RuntimeError("Invalid production JWT_SECRET_KEY")
        if not env.get("GEMINI_API_KEY", "").strip():
            raise RuntimeError("Missing GEMINI_API_KEY")
        for origin in origins:
            if not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", origin):
                raise RuntimeError("Invalid production CORS_ORIGINS")
    elif not origins:
        origins = [f"http://{host}:{port}" for host in ("127.0.0.1", "localhost")
                   for port in (5173, 5174)]
    return url, origins, prod
