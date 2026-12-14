resource "vault_generic_secret" "connection" {
  path = var.output

  data_json = jsonencode({
    email    = local.email
    hostname = local.hostname
    token    = jsondecode(terracurl_request.api_key.sensitive_response).key
    password = random_password.user.result
    url      = local.url
    username = local.email
  })
}
