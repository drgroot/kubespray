data "coderd_template" "agent" {
  name = "agent"
}

# Coder lists active and deprecated templates separately.
data "restful_resource" "templates" {
  for_each = toset(["false", "true"])
  id       = "/api/v2/organizations/${data.coderd_template.agent.organization_id}/templates"
  query    = { q = ["deprecated:${each.key}"] }
}

# Manage only the Agents permission. Template versions and user access stay independent.
resource "restful_resource" "template_agents" {
  for_each = {
    for template in flatten([for result in data.restful_resource.templates : result.output]) :
    template.id => template.id == data.coderd_template.agent.id
  }

  path          = "/api/v2/templates/${each.key}"
  create_method = "PATCH"
  update_method = "PATCH"
  body          = { agents_allowed = each.value }

  # Stop managing the permission without deleting the template or granting access.
  delete_method = "PATCH"
  delete_body   = {}
}
