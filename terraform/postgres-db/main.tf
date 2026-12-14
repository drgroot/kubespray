variable "credentialpath" {
  type = string
}

variable "passwordkey" {
  type = string
}

variable "name" {
  type = string
}

variable "database_name" {
  description = "Existing database name to preserve when migrating. Defaults to db_<name>."
  type        = string
  default     = null
}

variable "additional_databases" {
  description = "Additional databases owned by the application role."
  type        = set(string)
  default     = []
}

variable "enable_pgvector" {
  description = "Install pgvector in the application database. The server must provide the extension."
  type        = bool
  default     = false
}

variable "extensions" {
  description = "Additional extensions to install in the application's public schema."
  type        = set(string)
  default     = []
}

data "vault_generic_secret" "db_user_credentials" {
  path = var.credentialpath
}

locals {
  database_name = coalesce(var.database_name, "db_${var.name}")
  db_username   = var.name
  db_password   = data.vault_generic_secret.db_user_credentials.data[var.passwordkey]
}

resource "postgresql_role" "application" {
  name     = local.db_username
  login    = true
  password = local.db_password
}

resource "postgresql_database" "application" {
  name                   = local.database_name
  owner                  = postgresql_role.application.name
  alter_object_ownership = true
}

resource "postgresql_database" "additional" {
  for_each = var.additional_databases
  name     = each.value
  owner    = postgresql_role.application.name
}

resource "postgresql_schema" "public" {
  database      = postgresql_database.application.name
  name          = "public"
  owner         = postgresql_role.application.name
  if_not_exists = true
  drop_cascade  = true

  policy {
    role   = postgresql_role.application.name
    usage  = true
    create = true
  }
}

# Extensions are deleted before the database. Allow their dependent objects to be removed,
# just as when the public schema is dropped.
resource "postgresql_extension" "vector" {
  count        = var.enable_pgvector ? 1 : 0
  name         = "vector"
  database     = postgresql_database.application.name
  schema       = postgresql_schema.public.name
  drop_cascade = true
}

resource "postgresql_extension" "additional" {
  for_each = var.extensions

  name           = each.value
  database       = postgresql_database.application.name
  schema         = postgresql_schema.public.name
  create_cascade = true
  drop_cascade   = true

  depends_on = [postgresql_extension.vector]
}

resource "postgresql_grant" "database" {
  database    = postgresql_database.application.name
  role        = postgresql_role.application.name
  object_type = "database"
  privileges  = ["CONNECT", "CREATE", "TEMPORARY"]
}

resource "postgresql_grant" "schema" {
  database    = postgresql_database.application.name
  role        = postgresql_role.application.name
  schema      = postgresql_schema.public.name
  object_type = "schema"
  privileges  = ["USAGE", "CREATE"]
}

resource "postgresql_grant" "tables" {
  database    = postgresql_database.application.name
  role        = postgresql_role.application.name
  schema      = postgresql_schema.public.name
  object_type = "table"
  privileges  = ["SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"]
}

resource "postgresql_grant" "sequences" {
  database    = postgresql_database.application.name
  role        = postgresql_role.application.name
  schema      = postgresql_schema.public.name
  object_type = "sequence"
  privileges  = ["USAGE", "SELECT", "UPDATE"]
}

resource "postgresql_grant" "routines" {
  database    = postgresql_database.application.name
  role        = postgresql_role.application.name
  schema      = postgresql_schema.public.name
  object_type = "routine"
  privileges  = ["EXECUTE"]
}

resource "postgresql_default_privileges" "tables" {
  database    = postgresql_database.application.name
  owner       = postgresql_role.application.name
  role        = postgresql_role.application.name
  schema      = postgresql_schema.public.name
  object_type = "table"
  privileges  = ["SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"]
}

resource "postgresql_default_privileges" "sequences" {
  database    = postgresql_database.application.name
  owner       = postgresql_role.application.name
  role        = postgresql_role.application.name
  schema      = postgresql_schema.public.name
  object_type = "sequence"
  privileges  = ["USAGE", "SELECT", "UPDATE"]
}

resource "postgresql_default_privileges" "routines" {
  database    = postgresql_database.application.name
  owner       = postgresql_role.application.name
  role        = postgresql_role.application.name
  schema      = postgresql_schema.public.name
  object_type = "routine"
  privileges  = ["EXECUTE"]
}
