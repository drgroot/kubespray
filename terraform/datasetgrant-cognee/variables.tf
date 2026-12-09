locals {
  uuid_pattern    = "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
  kv_path_pattern = "^[^/[:space:]]+(/[^/[:space:]]+)+$"
}

variable "name" {
  description = "Label for the Cognee permission request."
  type        = string
  default     = "grant-cognee-dataset-permission"
}

variable "input" {
  description = "OpenBao KV v2 path to the grantor's user-cognee secret. The user must have share permission on the dataset."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex(local.kv_path_pattern, var.input))
    error_message = "Provide an OpenBao KV path such as onprem/dynamic/cognee-owner."
  }
}

variable "target" {
  description = "OpenBao KV v2 path to the recipient's user-cognee secret."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex(local.kv_path_pattern, var.target))
    error_message = "Provide an OpenBao KV path such as onprem/dynamic/cognee-recipient."
  }
}

variable "dataset_path" {
  description = "OpenBao KV v2 path published by dataset-cognee."
  type        = string
  default     = null

  validation {
    condition     = var.dataset_path == null || can(regex(local.kv_path_pattern, var.dataset_path))
    error_message = "Provide an OpenBao KV path such as onprem/dynamic/dataset-home."
  }

  validation {
    condition     = (var.dataset_path == null) != (var.dataset_id == null)
    error_message = "Set exactly one of dataset_path and dataset_id."
  }
}

variable "dataset_id" {
  description = "UUID of the Cognee dataset."
  type        = string
  default     = null

  validation {
    condition     = var.dataset_id == null || can(regex(local.uuid_pattern, var.dataset_id))
    error_message = "dataset_id must be a UUID."
  }
}

variable "permission" {
  description = "List of permissions to grant on the dataset. Use an empty list to revoke all managed permissions."
  type        = list(string)
  nullable    = false

  validation {
    condition     = alltrue([for permission in var.permission : try(contains(["read", "write", "delete", "share"], permission), false)])
    error_message = "Each permission must be read, write, delete, or share."
  }
}
