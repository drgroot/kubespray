variable "output" {
  description = "OpenBao KV path for the Coder service account username, SSH public key and API key."
  type        = string
}

resource "vault_generic_secret" "user" {
  depends_on = [restful_operation.token_metadata]
  path       = var.output

  data_json = jsonencode({
    username       = coderd_user.user.username
    ssh_public_key = local.ssh_public_key
    "api-key"      = restful_operation.api_key.sensitive_output.key
  })
}
