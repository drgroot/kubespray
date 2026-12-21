# Use the dashboard's template list. The coderd_template data source also
# reads /acl, which requires Premium even for a lookup by name.
data "restful_resource" "templates" {
  for_each = { active = "false", deprecated = "true" }
  id       = "/api/v2/templates"
  query    = { q = ["deprecated:${each.value}"] }

  lifecycle {
    postcondition {
      condition     = each.key != "active" || length([for t in self.output : t.id if t.name == "agent"]) == 1
      error_message = "Expected exactly one active Coder template named 'agent'."
    }
  }
}

locals {
  agent_template = one([for t in data.restful_resource.templates["active"].output : t if t.name == "agent"])
}

# Manage only the Agents permission. Template versions and user access stay independent.
resource "restful_resource" "template_agents" {
  for_each = {
    for template in flatten([for result in data.restful_resource.templates : result.output]) :
    template.id => template.id == local.agent_template.id
    if template.organization_id == local.agent_template.organization_id
  }

  path          = "/api/v2/templates/${each.key}"
  create_method = "PATCH"
  update_method = "PATCH"
  body          = { agents_allowed = each.value }

  # Stop managing the permission without deleting the template or granting access.
  delete_method = "PATCH"
  delete_body   = {}
}
