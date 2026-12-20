resource "time_rotating" "api_key" {
  rotation_days = 10
}

locals {
  keys_path        = "/api/v2/users/${coderd_user.user.id}/keys"
  lifetime_minutes = time_rotating.api_key.rotation_days * 24 * 60 + 20
}

# Coder only returns the secret on creation. Keep that response sensitive.
resource "restful_operation" "api_key" {
  method               = "POST"
  path                 = "${local.keys_path}/tokens"
  use_sensitive_output = true
  body = {
    token_name = "opentofu-${time_rotating.api_key.unix}"
    lifetime   = local.lifetime_minutes * 60 * 1000000000 # Coder expects nanoseconds.
  }

  lifecycle {
    create_before_destroy = true
    replace_triggered_by  = [time_rotating.api_key]

    postcondition {
      condition     = try(trimspace(self.sensitive_output.key) != "", false)
      error_message = "Coder did not return a user API key."
    }
  }
}

# Coder revokes tokens by ID. Look up the ID without putting the secret in a URL.
resource "restful_operation" "token_metadata" {
  method        = "GET"
  path          = "${local.keys_path}/tokens/${restful_operation.api_key.body.token_name}"
  delete_method = "DELETE"
  delete_path   = "${local.keys_path}/$(body.id)"

  lifecycle {
    create_before_destroy = true

    postcondition {
      condition     = try(self.output.user_id == coderd_user.user.id && startswith(restful_operation.api_key.sensitive_output.key, "${self.output.id}-"), false)
      error_message = "Coder returned token metadata that does not match the new user API key."
    }
  }
}
