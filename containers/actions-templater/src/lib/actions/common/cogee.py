from typing import cast

from src.com.actions.step import UsesStep
from src.com.actions.workflow import WORKFLOW_GENERATOR, Workflow
from src.com.repo import MODIFIERS, RepoContext
from src.com.repo.common import is_servc
from src.lib.actions.steps.actions.vault import process_vault_secrets

COGNEE_VAULT_PATH = "servc/data/iac/cognee"
COGNEE_DATASET = "servc-code"

INDEX_REPOSITORY = r"""set -euo pipefail
: "${COGNEE_API_KEY:?Missing Cognee API key}"
: "${REPOSITORY_TOKEN:?Missing repository read token}"

if [[ ! "$COGNEE_HOSTNAME" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ ]]; then
  echo 'Cognee hostname must be a DNS hostname.' >&2
  exit 1
fi
if [[ "$GITHUB_SERVER_URL" != https://* || ! "$REPOSITORY_TOKEN" =~ ^[a-zA-Z0-9_-]+$ ]]; then
  echo 'Cannot construct an authenticated HTTPS repository URL.' >&2
  exit 1
fi

repository_url="https://x-access-token:${REPOSITORY_TOKEN}@${GITHUB_SERVER_URL#https://}/${GITHUB_REPOSITORY}.git"
response=$(mktemp "$RUNNER_TEMP/cognee-remember.XXXXXX")
trap 'rm -f "$response"' EXIT
http_status=$(printf '%s' "$repository_url" | curl --silent --show-error --connect-timeout 15 --max-time 310 \
  --output "$response" --write-out '%{http_code}' \
  --header "X-Api-Key: $COGNEE_API_KEY" \
  --form 'raw_data=<-' \
  --form-string "datasetName=$COGNEE_DATASET" \
  --form-string 'content_type=code' \
  --form-string 'run_in_background=false' \
  "https://$COGNEE_HOSTNAME/api/v1/remember")

if [[ "$http_status" != 200 ]]; then
  echo "Cognee returned HTTP $http_status while indexing $GITHUB_REPOSITORY." >&2
  exit 1
fi
if ! jq -e --arg dataset "$COGNEE_DATASET" \
    '.status == "completed" and .dataset_name == $dataset and .items_processed == 1 and
     any(.items[]?; .kind == "code_repository" and .id != null)' \
    "$response" > /dev/null; then
  echo 'Cognee did not confirm that the repository graph completed.' >&2
  exit 1
fi
echo "Indexed $GITHUB_REPOSITORY in $COGNEE_DATASET."
"""


def cogee_workflow(ctx: RepoContext, modifiers: MODIFIERS) -> Workflow:
    outputs, read_vault = process_vault_secrets(
        "cognee",
        [
            {
                "path": COGNEE_VAULT_PATH,
                "key": "cognee-api-key",
                "value": "COGNEE_API_KEY",
            },
            {
                "path": COGNEE_VAULT_PATH,
                "key": "cognee-hostname",
                "value": "COGNEE_HOSTNAME",
            },
        ],
    )
    vault_step = cast(UsesStep, read_vault(ctx, modifiers))
    vault_step["name"] = "Read Cognee settings from OpenBao"
    vault_step["with"]["exportEnv"] = False
    return {
        "name": "Cognee Code Graph",
        "on": {"push": {"branches": [ctx.branch]}, "workflow_dispatch": {}},
        "permissions": {"contents": "read"},
        "concurrency": {"group": "cognee-code-graph", "cancel-in-progress": False},
        "jobs": {
            "index": {
                "if": "github.ref_name == github.event.repository.default_branch && github.ref_type == 'branch'",
                "runs-on": ["ubuntu-latest"],
                "timeout-minutes": 7,
                "steps": [
                    vault_step,
                    {
                        "name": "Index the repository in Cognee",
                        "env": {
                            **outputs,
                            "COGNEE_DATASET": COGNEE_DATASET,
                            "REPOSITORY_TOKEN": "${{ github.token }}",
                        },
                        "run": INDEX_REPOSITORY,
                    },
                ],
            },
        },
    }


cogee: WORKFLOW_GENERATOR = {
    "context_matchers": None,
    "context_checkers": [is_servc],
    "negative_matchers": None,
    "filename": ".github/workflows/cogee.yaml",
    "static": [],
    "function": cogee_workflow,
}
