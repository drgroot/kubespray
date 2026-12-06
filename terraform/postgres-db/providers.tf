variable "input" {
  type = string
}

data "vault_generic_secret" "credentials" {
  path = var.input
}

locals {
  db_port = tonumber(lookup(data.vault_generic_secret.credentials.data, "port", "5432"))
}

provider "postgresql" {
  superuser = false
  host      = data.vault_generic_secret.credentials.data["hostname"]
  port      = local.db_port
  database  = data.vault_generic_secret.credentials.data["database"]
  username  = data.vault_generic_secret.credentials.data["username"]
  password  = data.vault_generic_secret.credentials.data["password"]
  sslmode   = "disable"
}
