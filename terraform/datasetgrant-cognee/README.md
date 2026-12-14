# Cognee dataset grant

This workspace grants a Cognee user access to an existing dataset. It manages
each permission separately, so removing a permission from the list revokes
that permission. Destroy revokes every grant managed by the workspace.

```hcl
input      = "onprem/dynamic/cognee-owner"
target     = "onprem/dynamic/cognee-recipient"
dataset_path = "onprem/dynamic/dataset-home"
permission = ["read", "share"]
```

`input` and `target` are OpenBao KV v2 paths to `user-cognee` secrets with
`email`, `token`, and `password` fields. The workspace uses the `input` token
to grant and revoke access. That user needs `share` permission on the dataset.
It uses the `target` token to resolve the recipient's Cognee user ID.

Use the output path from `dataset-cognee`. Existing callers may supply `dataset_id` instead. Supported permissions are `read`, `write`,
`delete`, and `share`. Use `[]` to revoke all grants in this workspace without
destroying it.

Supply the S3 backend and OpenBao userpass settings used by the other
workspaces. The workspace connects to
`http://cognee.system-agents.svc.cluster.local:8000`.
