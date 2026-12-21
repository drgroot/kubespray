# coderd 0.0.31 does not expose Coder Agents' deployment-wide lifecycle settings.
resource "restful_resource" "chat_lifecycle" {
  for_each = {
    workspace-ttl        = { field = "workspace_ttl_ms", value = 60 * 60 * 1000, default = 0 }
    auto-archive-days    = { field = "auto_archive_days", value = 3, default = 0 }
    retention-days       = { field = "retention_days", value = 1, default = 30 }
    debug-retention-days = { field = "debug_retention_days", value = 5, default = 30 }
  }

  path          = "/api/v2/chats/config/${each.key}"
  create_method = "PUT"
  update_method = "PUT"
  body          = { (each.value.field) = each.value.value }

  # The API has no DELETE operation. Restore Coder's defaults on destroy.
  delete_method = "PUT"
  delete_body   = { (each.value.field) = each.value.default }
}
