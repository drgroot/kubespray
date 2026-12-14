variable "output" {
  description = "Vault path where the model connection secret is written."
  type        = string
}

resource "vault_generic_secret" "model" {
  path = var.output

  depends_on = [litellm_key.model]

  data_json = jsonencode({
    api-key        = local.api_key
    model-endpoint = "${local.gateway_url}/v1"
  })
}
