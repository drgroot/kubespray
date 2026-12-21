ephemeral "vault_kv_secret_v2" "owner" {
  mount = split("/", var.input)[0]
  name  = trimprefix(var.input, "${split("/", var.input)[0]}/")
}

provider "terracurl" {
  default_headers = {
    "Content-Type" = "application/json"
    "X-Api-Key"    = ephemeral.vault_kv_secret_v2.owner.data["token"]
  }
}

resource "terraform_data" "identity" {
  triggers_replace = [var.input, var.name]
}

resource "terracurl_request" "dataset" {
  name           = "create-cognee-dataset"
  url            = "http://cognee.system-agents.svc.cluster.local:8000/api/v1/datasets"
  method         = "POST"
  request_body   = jsonencode({ name = var.name })
  response_codes = ["200"]
  timeout        = 30
  # Create can return an existing dataset containing memories.
  skip_destroy = true

  lifecycle {
    replace_triggered_by = [terraform_data.identity]
    postcondition {
      condition = try(
        jsondecode(self.response).name == var.name &&
        can(regex(local.uuid_pattern, jsondecode(self.response).id)) &&
        can(regex(local.uuid_pattern, try(jsondecode(self.response).ownerId, jsondecode(self.response).owner_id))),
        false
      )
      error_message = "Cognee must return the requested dataset name and valid dataset and owner IDs."
    }
  }
}

locals {
  dataset = jsondecode(terracurl_request.dataset.response)
}

resource "vault_generic_secret" "dataset" {
  path = var.output
  data_json = jsonencode({
    name  = local.dataset.name
    id    = local.dataset.id
    owner = try(local.dataset.ownerId, local.dataset.owner_id)
  })
}
