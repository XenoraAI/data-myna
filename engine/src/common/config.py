"""Settings the app passes in when it starts the engine (electron/engine.ts). Read once at import."""
import os
from pathlib import Path

DATA_DIR = Path(os.getenv("DM_DATA_DIR") or Path.home() / ".datamyna-dev")
APP_DB = DATA_DIR / "app.db"
FILES_DIR = DATA_DIR / "files"  # one DuckDB database per file source

# Per-launch secret: every request must carry it, so no other program or web page can use the engine.
TOKEN = os.getenv("DM_TOKEN", "")
# Fernet key that encrypts API keys and database passwords. The app keeps it in the OS keychain.
DATASOURCE_SECRET_KEY = os.getenv("DM_SECRET_KEY", "")

LLM_MAX_TOKENS = 16000  # reasoning counts towards it
LLM_TIMEOUT_S = 180.0

# Guardrails (per data source settings can only lower these)
SQL_MAX_ROWS = 5000
SQL_TIMEOUT_MS = 60000
CHANGE_TIMEOUT_MS = 600_000  # an index on a large table takes minutes; Stop works
EXPORT_TIMEOUT_MS = 3_600_000
SQL_MAX_ATTEMPTS = 3
AGENT_MAX_STEPS = 12  # Investigate: tool calls per question
# The user's own computer connects, so localhost and office networks are normal here. A server would refuse them.
ALLOW_PRIVATE_DB_HOSTS = True
CONNECT_TIMEOUT_S = 10
