variable "name" {
  description = "Prefix for the LiteLLM virtual key alias."
  type        = string
  nullable    = false

  validation {
    condition     = trimspace(var.name) != ""
    error_message = "name must not be empty."
  }
}

variable "model" {
  description = "Comma-separated public LiteLLM model names that the virtual key can access."
  type        = string
  nullable    = false

  validation {
    condition = alltrue([
      for name in split(",", var.model) :
      trimspace(name) != "" &&
      !strcontains(name, "*") &&
      !contains(["all-proxy-models", "all-team-models", "no-default-models"], trimspace(name))
    ])
    error_message = "Provide one or more explicit LiteLLM model names separated by commas."
  }
}

variable "enable_expire" {
  description = "Rotation interval in whole hours, or false to disable rotation. The default 1d is 24 hours."
  type        = string
  default     = "1d"
  nullable    = false

  validation {
    condition = contains(["false", "1d"], lower(trimspace(var.enable_expire))) || try(
      tonumber(var.enable_expire) >= 1 && floor(tonumber(var.enable_expire)) == tonumber(var.enable_expire),
      false,
    )
    error_message = "enable_expire must be false, 1d, or a positive whole number of hours."
  }
}

data "litellm_models" "available" {}

locals {
  # The LiteLLM provider accepts key as a write-only input.
  api_key = "sk-${random_password.credential.result}"

  rotation_interval = lower(trimspace(var.enable_expire))
  models            = sort(distinct([for name in split(",", var.model) : trimspace(name)]))
  public_models = toset([
    for model in data.litellm_models.available.models : model.model_name
    if model.team_id == null || model.team_id == ""
  ])
  missing_models = setsubtract(toset(local.models), local.public_models)
}

resource "time_rotating" "credential" {
  count = local.rotation_interval == "false" ? 0 : 1

  rotation_hours = local.rotation_interval == "1d" ? 24 : tonumber(var.enable_expire)
}

resource "random_password" "credential" {
  length  = 48
  special = false

  keepers = {
    rotation = coalesce(one(time_rotating.credential[*].rotation_rfc3339), "disabled")
  }
}

resource "litellm_key" "model" {
  # Replacements need a distinct alias while the previous key is still active.
  key       = local.api_key
  key_alias = "${var.name}-${substr(sha256(local.api_key), 0, 16)}"
  key_type  = "llm_api"
  models    = local.models

  lifecycle {
    create_before_destroy = true
    replace_triggered_by  = [random_password.credential]

    precondition {
      condition     = length(local.missing_models) == 0
      error_message = "LiteLLM has no public deployment for ${join(", ", sort(tolist(local.missing_models)))}."
    }
  }
}
