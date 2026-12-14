variable "output" {
  type = string
}

resource "vault_generic_secret" "secrets" {
  path = var.output

  depends_on = [postgresql_database.additional, postgresql_extension.vector, postgresql_extension.additional]

  data_json = jsonencode({
    "database" : postgresql_database.application.name,
    "hostname" : data.vault_generic_secret.credentials.data["hostname"],
    "password" : local.db_password,
    "port" : local.db_port,
    "schema" : "public",
    "url" : format(
      "postgres://%s:%s@%s:%s/%s",
      postgresql_role.application.name,
      local.db_password,
      data.vault_generic_secret.credentials.data["hostname"],
      local.db_port,
      postgresql_database.application.name,
    ),
    "username" : postgresql_role.application.name,
  })
}
