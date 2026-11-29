# LiteLLM Model

Provisions a LiteLLM virtual key with access to one or more existing public models and writes its connection details to OpenBao. Adapted from ServC's `servc-iac-model-litellm` module for the on-premises gateway.

| Input | Description | Default |
| --- | --- | --- |
| `name` | Prefix for the virtual key alias. A unique suffix allows the old and new keys to coexist during rotation. | Required |
| `input` | Vault path containing the LiteLLM gateway credentials. | Required |
| `model` | Comma-separated public model names registered with the LiteLLM gateway. Surrounding spaces and duplicate names are ignored. | Required |
| `output` | Vault path for the model connection secret. | Required |
| `enable_expire` | Rotation interval in whole hours or `"false"` to disable rotation. | `"1d"` (24 hours) |

The input OpenBao secret contains `master-key` and the LiteLLM gateway `url`. When it includes `internal-url`, the module uses that URL for provisioning and model connections.

The module writes these fields to the output Vault path.

| Field | Value |
| --- | --- |
| `api-key` | Generated LiteLLM virtual key |
| `model-endpoint` | LiteLLM API base ending in `/v1` |

The module checks that every requested name has a public deployment. LiteLLM routes each request among deployments of that public name. The gateway must accept custom virtual key values and expose the model names in `/v1/model/info`.

The first reconciliation after the rotation interval creates a replacement key and revokes the old one. Consumers must reload the Vault secret to use the replacement. Terraform state contains the credentials. To rotate on demand, replace `random_password.credential`.
