locals {
  uuid_pattern    = "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
  kv_path_pattern = "^[^/[:space:]]+(/[^/[:space:]]+)+$"
}

variable "name" {
  description = "Name of the Cognee dataset."
  type        = string
  nullable    = false

  validation {
    condition     = trimspace(var.name) != "" && var.name == trimspace(var.name)
    error_message = "Provide a nonempty dataset name without leading or trailing whitespace."
  }
}

variable "input" {
  description = "OpenBao KV v2 path to the dataset owner's Cognee credentials."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex(local.kv_path_pattern, var.input))
    error_message = "Provide an OpenBao KV path such as onprem/dynamic/cognee-owner."
  }
}

variable "output" {
  description = "OpenBao KV v2 path to the dataset metadata."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex(local.kv_path_pattern, var.output))
    error_message = "Provide an OpenBao KV path such as onprem/dynamic/dataset-home."
  }
}

