"""Settings, read once from environment variables (with local-dev defaults)."""
import os

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://rush:rush@127.0.0.1:5432/rush")
REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")

# Postgres connections per worker process. workers x (this + 1 for the demo dashboard)
# must stay under Postgres' max_connections (default 100, a few reserved): 8 x 11 = 88.
PG_POOL_SIZE = int(os.getenv("PG_POOL_SIZE", "10"))
REDIS_POOL_SIZE = int(os.getenv("REDIS_POOL_SIZE", "200"))

# Protects /admin endpoints. Fine for local dev; set a real value anywhere else.
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "dev")

# Signs waiting-room tokens for the edge queue (app/edge.py). The server and the edge
# nodes share it, the way a CDN worker would hold a secret. Set a real value anywhere else.
EDGE_SECRET = os.getenv("EDGE_SECRET", "dev-edge-secret")

# How often each worker looks for expired holds and lets the next queue batch in.
REAPER_INTERVAL_S = float(os.getenv("REAPER_INTERVAL_S", "0.25"))
