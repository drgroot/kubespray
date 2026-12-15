variable "name" {
  type = string
}

variable "region" {
  description = "OVHcloud Object Storage region."
  type        = string
  default     = "BHS"
}

locals {
  project    = data.vault_generic_secret.credentials.data["project"]
  region     = lower(var.region)
  endpoint   = "https://s3.${local.region}.io.cloud.ovh.net"
  bucket_arn = "arn:aws:s3:::${ovh_cloud_project_storage.bucket.name}"

  access = {
    read = {
      bucket_actions = ["s3:GetBucketLocation", "s3:ListBucket", "s3:ListBucketVersions"]
      object_actions = ["s3:GetObject"]
    }
    read-write = {
      bucket_actions = [
        "s3:GetBucketLocation",
        "s3:ListBucket",
        "s3:ListBucketMultipartUploads",
        "s3:ListBucketVersions",
      ]
      object_actions = [
        "s3:AbortMultipartUpload",
        "s3:DeleteObject",
        "s3:GetObject",
        "s3:ListMultipartUploadParts",
        "s3:PutObject",
      ]
    }
  }
}

# Use the v1 bucket API supported by the existing OVH credentials.
resource "ovh_cloud_project_storage" "bucket" {
  service_name = local.project
  region_name  = upper(var.region)
  name         = var.name
}

resource "ovh_cloud_project_user" "bucket" {
  for_each = local.access

  service_name = local.project
  description  = "${var.name}-${each.key}"
  role_names   = ["objectstore_operator"]
}

resource "ovh_cloud_project_user_s3_policy" "bucket" {
  for_each = local.access

  service_name = local.project
  user_id      = ovh_cloud_project_user.bucket[each.key].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = each.value.bucket_actions
        Resource = local.bucket_arn
      },
      {
        Effect   = "Allow"
        Action   = each.value.object_actions
        Resource = "${local.bucket_arn}/*"
      },
    ]
  })
}

resource "time_rotating" "write_credential" {
  rotation_days = 3
}

resource "ovh_cloud_project_user_s3_credential" "read" {
  service_name = local.project
  user_id      = ovh_cloud_project_user.bucket["read"].id
}

resource "ovh_cloud_project_user_s3_credential" "read_write" {
  service_name = local.project
  user_id      = ovh_cloud_project_user.bucket["read-write"].id

  lifecycle {
    create_before_destroy = true
    replace_triggered_by  = [time_rotating.write_credential]
  }
}

moved {
  from = ovh_cloud_project_user_s3_credential.bucket["read"]
  to   = ovh_cloud_project_user_s3_credential.read
}

moved {
  from = ovh_cloud_project_user_s3_credential.bucket["read-write"]
  to   = ovh_cloud_project_user_s3_credential.read_write
}
