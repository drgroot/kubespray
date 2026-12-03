from src.com.actions.step import STEP_GENERATOR
from src.lib import JQ_VERSION, NODEJS_VERSION, PYTHON_VERSION
from src.lib.actions.steps.actions import (
    SETUP_JQ_VERSION,
    SETUP_NODE_VERSION,
    SETUP_PYTHON_VERSION,
)

# Gitea's workflow token cannot authenticate downloads from github.com.
# Keep GitHub's normal default when the organization secret is unavailable.
GITHUB_DOWNLOAD_TOKEN = (
    "${{ secrets.GH_ACTIONS_DOWNLOAD_TOKEN || "
    "(github.server_url == 'https://github.com' && github.token || '') }}"
)


nodejs: STEP_GENERATOR = lambda ctx, m: {
    "uses": f"actions/setup-node@{m.get('setup_node_version', SETUP_NODE_VERSION)}",
    "with": {
        "node-version": m.get("node_version", NODEJS_VERSION),
        "token": GITHUB_DOWNLOAD_TOKEN,
        **({"cache": "npm", "cache-dependency-path": m["npm_cache_path"]} if m.get("npm_cache_path") else {}),
    },
}

python: STEP_GENERATOR = lambda ctx, m: {
    "uses": f"actions/setup-python@{m.get('setup_python_version', SETUP_PYTHON_VERSION)}",
    "with": {
        "python-version": m.get("python_version", PYTHON_VERSION),
        "token": GITHUB_DOWNLOAD_TOKEN,
    },
}

jq: STEP_GENERATOR = lambda ctx, m: {
    "uses": f"dcarbone/install-jq-action@{m.get('setup_jq_version', SETUP_JQ_VERSION)}",
    "with": {
        "version": m.get("jq_version", JQ_VERSION),
    },
}
