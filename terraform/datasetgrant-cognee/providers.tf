ephemeral "vault_kv_secret_v2" "cognee" {
  for_each = {
    grantor = var.input
    target  = var.target
  }

  mount = split("/", each.value)[0]
  name  = trimprefix(each.value, "${split("/", each.value)[0]}/")
}

provider "terracurl" {
  default_headers = {
    "Content-Type" = "application/json"
    "X-Api-Key"    = ephemeral.vault_kv_secret_v2.cognee["grantor"].data["token"]
  }
}

provider "terracurl" {
  alias = "target"

  default_headers = {
    "X-Api-Key" = ephemeral.vault_kv_secret_v2.cognee["target"].data["token"]
  }
}
