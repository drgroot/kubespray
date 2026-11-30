variable "output" {
  type = string
}

resource "vault_generic_secret" "connection" {
  path = var.output

  depends_on = [ovh_cloud_project_user_s3_policy.bucket]

  data_json = jsonencode({
    accesskey      = ovh_cloud_project_user_s3_credential.bucket["read-write"].access_key_id
    blob-url       = local.endpoint
    bucket         = ovh_cloud_storage_object_bucket.bucket.name
    region         = local.region
    secretkey      = ovh_cloud_project_user_s3_credential.bucket["read-write"].secret_access_key
    read_accesskey = ovh_cloud_project_user_s3_credential.bucket["read"].access_key_id
    read_secretkey = ovh_cloud_project_user_s3_credential.bucket["read"].secret_access_key
    rclone         = <<-EOT
      [s3]
      type = alias
      remote = s3-main:${ovh_cloud_storage_object_bucket.bucket.name}

      [s3-main]
      type = s3
      provider = OVHcloud
      access_key_id = ${ovh_cloud_project_user_s3_credential.bucket["read-write"].access_key_id}
      secret_access_key = ${ovh_cloud_project_user_s3_credential.bucket["read-write"].secret_access_key}
      endpoint = ${local.endpoint}
      region = ${local.region}
      no_check_bucket = true
    EOT
    warehouse      = "s3://${ovh_cloud_storage_object_bucket.bucket.name}"
  })
}
