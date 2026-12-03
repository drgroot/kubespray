import os

ACTION_DEFAULT_DEPENDABOT_INTERVAL = os.getenv(
    "ACTION_DEFAULT_DEPENDABOT_INTERVAL", "daily"
)
NODEJS_VERSION = os.getenv("NODEJS_VERSION", "lts/*") or "lts/*"
PYTHON_VERSION = float(os.getenv("PYTHON_VERSION", "3.14") or "3.14")
JQ_VERSION = os.getenv("JQ_VERSION", "1.6")
VAULT_VERSION = os.getenv("VAULT_ACTION", "v2")
ORAS_VERSION = os.getenv("ORAS_VERSION", "1.2.2")
