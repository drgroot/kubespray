variable "input" {
  description = "OpenBao KV v2 path containing the Coder deployment URL (url) and API token (token)."
  type        = string
}

ephemeral "vault_kv_secret_v2" "coder" {
  mount = split("/", var.input)[0]
  name  = trimprefix(var.input, "${split("/", var.input)[0]}/")
}

locals {
  url   = trimsuffix(trimspace(ephemeral.vault_kv_secret_v2.coder.data["url"]), "/")
  token = trimspace(ephemeral.vault_kv_secret_v2.coder.data["token"])
}

provider "coderd" {
  url   = local.url
  token = local.token
}

provider "restful" {
  base_url = local.url
  header   = { "Coder-Session-Token" = local.token }
}
