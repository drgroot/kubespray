# Cognee user

This module registers a user on self-hosted Cognee, generates a password, and
creates a persistent API key for the user. The email address is the login
username. The OpenBao KV v2 secret at `output` contains `email` and
`username` with the same value, plus `token`, `password`, `url`, and
`hostname`. Send `token` in the `X-Api-Key` header.

Pass these variables when running the module as a workspace.

```hcl
email  = "automation@example.com"
output = "onprem/dynamic/cognee-automation"
```

Supply the S3 backend configuration and OpenBao userpass credentials used by the
other modules in this repository. Use a distinct state key and OpenBao path for
each account.

The default `cognee_url` is `http://cognee.system-agents.svc.cluster.local:8000`.
Use a runner with cluster access or override `cognee_url` with an API origin the
runner can reach. Cognee needs registration, authentication, and backend access
control enabled. Use Terraform 1.11 or later, or OpenTofu with write-only argument
support.

Set `public_url` to publish a client-facing URL while provisioning through the
internal API. The stored URL and hostname default to those from `cognee_url`.

Terraform state contains the password and API key. Use a protected state backend.

Repeat applies keep the generated password and API key in state, including
when the key has changed in Cognee. Use
`-replace=terracurl_request.api_key` to rotate the key.
With key hashing enabled, Cognee returns the raw key only when it creates it.
If Cognee creates a key but the response is lost, revoke that key in Cognee
before retrying.

Destroy revokes the managed key and leaves the Cognee account and its data in
place because deleting the account requires a Cognee superuser. Applying again
with fresh state requires an unused email address.
