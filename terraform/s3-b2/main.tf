variable "name" {
  type = string
}

variable "lifecyle" {
  description = "Whether to delete non-current file versions after 60 days. Set to the string \"true\" to enable."
  type        = string
  default     = "false"
}

variable "enable_expire" {
  description = "Rotation interval in whole hours, 1d, 2d, or false to disable rotation. The default 2d is 48 hours."
  type        = string
  default     = "2d"
  nullable    = false

  validation {
    condition = contains(["false", "1d", "2d"], lower(trimspace(var.enable_expire))) || try(
      tonumber(var.enable_expire) >= 1 && floor(tonumber(var.enable_expire)) == tonumber(var.enable_expire),
      false,
    )
    error_message = "enable_expire must be false, 1d, 2d, or a positive whole number of hours."
  }
}

locals {
  rotation_interval = lower(trimspace(var.enable_expire))
  rotation_hours    = { "1d" = 24, "2d" = 48 }
  credential_suffix = local.rotation_interval == "false" ? "" : "-${time_rotating.credentials[0].unix}"
}

data "b2_account_info" "account" {

}

resource "b2_bucket" "datalake" {
  bucket_name = var.name
  bucket_type = "allPrivate"

  dynamic "lifecycle_rules" {
    for_each = var.lifecyle == "true" ? [1] : []

    content {
      file_name_prefix             = ""
      days_from_hiding_to_deleting = 60
    }
  }
}

resource "time_rotating" "credentials" {
  count = local.rotation_interval == "false" ? 0 : 1

  rotation_hours = lookup(local.rotation_hours, local.rotation_interval, try(tonumber(local.rotation_interval), null))
}

resource "b2_application_key" "read" {
  key_name     = "${var.name}-read${local.credential_suffix}"
  bucket_id    = b2_bucket.datalake.bucket_id
  capabilities = ["listBuckets", "listFiles", "readFiles"]

  lifecycle {
    create_before_destroy = true
  }
}

resource "b2_application_key" "read_write" {
  key_name  = "${var.name}-read-write${local.credential_suffix}"
  bucket_id = b2_bucket.datalake.bucket_id
  capabilities = [
    "listBuckets",
    "listFiles",
    "readFiles",
    "writeFiles",
    "deleteFiles",
  ]

  lifecycle {
    create_before_destroy = true
  }
}
