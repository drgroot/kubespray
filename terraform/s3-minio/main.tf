variable "name" {
  type = string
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
}

resource "minio_s3_bucket" "datalake" {
  bucket        = var.name
  acl           = "private"
  force_destroy = true
}

resource "time_rotating" "credentials" {
  count = local.rotation_interval == "false" ? 0 : 1

  rotation_hours = lookup(local.rotation_hours, local.rotation_interval, try(tonumber(local.rotation_interval), null))
}

resource "random_password" "credential" {
  for_each = local.rotation_interval == "false" ? toset([]) : toset(["read", "read_write"])

  length  = 40
  special = false

  keepers = {
    rotation = time_rotating.credentials[0].rfc3339
  }
}

resource "minio_iam_user" "datalake" {
  name   = var.name
  secret = local.rotation_interval == "false" ? null : random_password.credential["read_write"].result
}

resource "minio_iam_user" "read" {
  name   = "${var.name}-read"
  secret = local.rotation_interval == "false" ? null : random_password.credential["read"].result
}

resource "minio_iam_policy" "datalake" {
  name = "${var.name}-read-write"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "s3:GetBucketLocation",
          "s3:ListBucket",
          "s3:ListBucketMultipartUploads",
          "s3:ListBucketVersions",
        ]
        Resource = minio_s3_bucket.datalake.arn
      },
      {
        Effect = "Allow"
        Action = [
          "s3:AbortMultipartUpload",
          "s3:DeleteObject",
          "s3:GetObject",
          "s3:ListMultipartUploadParts",
          "s3:PutObject",
        ]
        Resource = "${minio_s3_bucket.datalake.arn}/*"
      },
    ]
  })
}

resource "minio_iam_policy" "read" {
  name = "${var.name}-read"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "s3:GetBucketLocation",
          "s3:ListBucket",
          "s3:ListBucketVersions",
        ]
        Resource = minio_s3_bucket.datalake.arn
      },
      {
        Effect = "Allow"
        Action = [
          "s3:GetObject",
        ]
        Resource = "${minio_s3_bucket.datalake.arn}/*"
      },
    ]
  })
}

resource "minio_iam_user_policy_attachment" "datalake" {
  user_name   = minio_iam_user.datalake.id
  policy_name = minio_iam_policy.datalake.id
}

resource "minio_iam_user_policy_attachment" "read" {
  user_name   = minio_iam_user.read.id
  policy_name = minio_iam_policy.read.id
}
