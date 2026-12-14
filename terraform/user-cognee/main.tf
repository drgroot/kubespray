locals {
  auth_url = "${trimsuffix(trimspace(var.cognee_url), "/")}/api/v1/auth"
  email    = trimspace(var.email)
  url      = trimsuffix(trimspace(coalesce(var.public_url, var.cognee_url)), "/")
  hostname = regex("^https?://(\\[[^]]+\\]|[^:/]+)", local.url)[0]
}

resource "random_password" "user" {
  length      = 32
  special     = false
  min_upper   = 1
  min_lower   = 1
  min_numeric = 1

  keepers = {
    email = local.email
  }
}

resource "terracurl_request" "registration" {
  name   = "register-${local.email}"
  url    = "${local.auth_url}/register"
  method = "POST"
  headers_wo = {
    "Content-Type" = "application/json"
  }
  headers_wo_version = 1
  request_body_wo = jsonencode({
    email    = local.email
    password = random_password.user.result
  })
  request_body_wo_version = 1
  response_codes          = ["201", "400"]
  skip_destroy            = true
  timeout                 = 30

  lifecycle {
    replace_triggered_by = [random_password.user]

    # Cognee reports a duplicate email as 400. The login below verifies that
    # the saved password matches before issuing a key for an existing account.
    postcondition {
      condition = (
        self.status_code == "201" ||
        try(jsondecode(self.response).detail == "REGISTER_USER_ALREADY_EXISTS", false)
      )
      error_message = "Cognee rejected the user registration."
    }
  }
}

ephemeral "terracurl_request" "login" {
  depends_on = [terracurl_request.registration]

  name   = "login-cognee-user"
  url    = "${local.auth_url}/login"
  method = "POST"
  headers = {
    "Content-Type" = "application/x-www-form-urlencoded"
  }
  request_body       = "username=${urlencode(local.email)}&password=${urlencode(random_password.user.result)}"
  response_codes     = ["200"]
  response_sensitive = true
  skip_close         = true
  skip_renew         = true
  timeout            = 30
}

resource "terracurl_request" "api_key" {
  name   = "create-cognee-api-key"
  url    = "${local.auth_url}/api-keys"
  method = "POST"
  headers_wo = {
    "Content-Type"  = "application/json"
    "Authorization" = "Bearer ${jsondecode(ephemeral.terracurl_request.login.sensitive_response).access_token}"
  }
  headers_wo_version      = 1
  request_body_wo         = jsonencode({ name = var.name })
  request_body_wo_version = 1
  response_codes          = ["200"]
  response_sensitive      = true
  timeout                 = 30

  skip_destroy   = false
  destroy_url    = "${local.auth_url}/api-keys/{response.id}"
  destroy_method = "DELETE"
  destroy_headers_wo = {
    "X-Api-Key" = "{response.key}"
  }
  destroy_headers_wo_version = 1
  destroy_response_codes     = ["200", "204", "404"]
  destroy_timeout            = 30

  lifecycle {
    replace_triggered_by = [terracurl_request.registration]

    postcondition {
      condition = try(
        trimspace(jsondecode(self.sensitive_response).key) != "" &&
        trimspace(jsondecode(self.sensitive_response).id) != "",
        false
      )
      error_message = "Cognee did not return an API key and its ID."
    }
  }
}
