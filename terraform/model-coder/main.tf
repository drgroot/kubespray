variable "name" {
  description = "Public model name allowed by the LiteLLM virtual key."
  type        = string
}

variable "litellm_input" {
  description = "OpenBao path containing the model-litellm connection secret."
  type        = string
}

data "vault_generic_secret" "litellm" {
  path = var.litellm_input
}

resource "coderd_ai_provider" "litellm" {
  name         = "litellm"
  display_name = "LiteLLM"
  type         = "openai"
  enabled      = true
  base_url     = data.vault_generic_secret.litellm.data["model-endpoint"]

  api_key_wo         = data.vault_generic_secret.litellm.data["api-key"]
  api_key_wo_version = tonumber(data.vault_generic_secret.litellm.data["key-version"])
}

resource "coderd_agents_model" "model" {
  depends_on = [restful_resource.template_agents]

  organization_id = data.coderd_template.agent.organization_id
  ai_provider_id  = coderd_ai_provider.litellm.id
  model           = var.name
  enabled         = true
  context_limit   = 150000

  # LiteLLM serves this alias in Responses mode.
  model_config = jsonencode({
    openai_config = { use_responses_api = true }
  })
}

resource "coderd_agents_default_model" "default" {
  organization_id = coderd_agents_model.model.organization_id
  model_id        = coderd_agents_model.model.id
}

# Coder manages additional instructions once per deployment.
resource "coderd_agents_system_prompt" "instructions" {
  system_prompt                 = trimspace(file("${path.module}/preprompt.md"))
  include_default_system_prompt = true
}
