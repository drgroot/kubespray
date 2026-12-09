data "vault_generic_secret" "dataset" {
  count = var.dataset_path == null ? 0 : 1
  path  = var.dataset_path

  lifecycle {
    postcondition {
      condition     = can(regex(local.uuid_pattern, self.data["id"]))
      error_message = "The Cognee dataset KV record must contain a valid dataset UUID in id."
    }
  }
}

locals {
  api_url      = "http://cognee.system-agents.svc.cluster.local:8000/api/v1"
  dataset_id   = lower(var.dataset_path == null ? var.dataset_id : nonsensitive(data.vault_generic_secret.dataset[0].data["id"]))
  principal_id = nonsensitive(jsondecode(data.terracurl_request.target.sensitive_response).id)
  grant_url    = "${local.api_url}/permissions/datasets/${local.principal_id}"
}

data "terracurl_request" "target" {
  provider = terracurl.target

  name               = "lookup-cognee-target"
  url                = "${local.api_url}/users/me"
  method             = "GET"
  response_codes     = ["200"]
  response_sensitive = true
  timeout            = 30

  lifecycle {
    postcondition {
      condition     = can(regex(local.uuid_pattern, jsondecode(self.sensitive_response).id))
      error_message = "Cognee did not return a valid user ID for the target API key."
    }
  }
}

resource "terraform_data" "dataset" {
  triggers_replace = local.dataset_id
}

resource "terracurl_request" "grant" {
  for_each = toset(var.permission)

  name                    = var.name
  url                     = local.grant_url
  method                  = "POST"
  request_parameters      = { permission_name = each.key }
  request_body_wo         = jsonencode([local.dataset_id])
  request_body_wo_version = 1
  response_codes          = ["200"]
  timeout                 = 30

  skip_destroy                    = false
  destroy_url                     = local.grant_url
  destroy_method                  = "DELETE"
  destroy_request_parameters      = { permission_name = each.key }
  destroy_request_body_wo         = jsonencode([local.dataset_id])
  destroy_request_body_wo_version = 1
  destroy_response_codes          = ["200"]
  destroy_timeout                 = 30

  lifecycle {
    replace_triggered_by = [terraform_data.dataset]
  }
}
