variable "push_gitea" {
  description = "Optional OpenBao KV v2 path to the user's token-gitea credentials."
  type        = string
  default     = null

  validation {
    condition     = var.push_gitea == null || can(regex("^[^/[:space:]]+(/[^/[:space:]]+)+$", var.push_gitea))
    error_message = "Provide a KV path such as onprem/dynamic/gitea-chintan or omit push_gitea."
  }
}

variable "gitea_url" {
  description = "Gitea base URL for SSH key registration."
  type        = string
  default     = "http://gitea-http.kube-platform.svc.cluster.local:3000"
}

ephemeral "vault_kv_secret_v2" "gitea" {
  count = var.push_gitea == null ? 0 : 1

  mount = split("/", var.push_gitea)[0]
  name  = trimprefix(var.push_gitea, "${split("/", var.push_gitea)[0]}/")
}

provider "restful" {
  alias    = "gitea"
  base_url = trimsuffix(var.gitea_url, "/")
  header = var.push_gitea == null ? {} : {
    Authorization = "token ${ephemeral.vault_kv_secret_v2.gitea[0].data["token"]}"
  }
}

# gitea_public_key uses the admin API. This endpoint manages the token owner's keys.
resource "restful_resource" "gitea_key" {
  count    = var.push_gitea == null ? 0 : 1
  provider = restful.gitea

  path      = "/api/v1/user/keys"
  read_path = "$(path)/$(body.id)"
  body = {
    title = "coder-${coderd_user.user.username}"
    key   = local.ssh_public_key
  }

  # Gitea keys are immutable.
  force_new_attrs = ["key", "title"]
}
