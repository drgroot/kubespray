# Reauthenticate Codex in LiteLLM

Run this from a terminal with access to the cluster to sign in again with the ChatGPT account that LiteLLM uses for Codex.

```bash
kubectl -n system-agents exec -it deploy/litellm -- sh -ec '
  token_dir="$CHATGPT_TOKEN_DIR"
  login_dir="$(mktemp -d "$token_dir/.reauth.XXXXXX")"
  CHATGPT_TOKEN_DIR="$login_dir" python -c \
    "from litellm.llms.chatgpt.authenticator import Authenticator; Authenticator().get_access_token()"
  test -s "$login_dir/auth.json"
  mv -f "$login_dir/auth.json" "$token_dir/auth.json"
  rmdir "$login_dir"
'
```

Open the URL printed in your terminal, sign in to ChatGPT, and enter the device code. The command forces a fresh sign-in and replaces the saved credentials on the persistent volume once login succeeds. [LiteLLM device login docs](https://docs.litellm.ai/docs/providers/chatgpt#authentication)

LiteLLM rereads the credential file on each request. If the Codex models failed to initialize at startup, restart the deployment after signing in. [LiteLLM proxy docs](https://docs.litellm.ai/docs/providers/chatgpt#sign-in-before-starting-the-proxy)

```bash
kubectl -n system-agents rollout restart deployment/litellm
```
