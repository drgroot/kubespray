variable "input" {
  description = "Vault path containing the LiteLLM gateway credentials."
  type        = string
}

provider "vault" {
  skip_child_token = true
  auth_login_userpass {}
}

data "vault_generic_secret" "credentials" {
  path = var.input
}

locals {
  gateway_url = trimsuffix(trimsuffix(coalesce(
    lookup(data.vault_generic_secret.credentials.data, "internal-url", ""),
    data.vault_generic_secret.credentials.data["url"],
  ), "/"), "/v1")
}

provider "litellm" {
  api_base = local.gateway_url
  api_key  = data.vault_generic_secret.credentials.data["master-key"]
}
