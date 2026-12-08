variable "name" {
  description = "Label for the Cognee API key."
  type        = string
  default     = "terraform"
}

variable "cognee_url" {
  description = "Base URL of the self-hosted Cognee API, without /api/v1."
  type        = string
  default     = "http://cognee.system-agents.svc.cluster.local:8000"
  nullable    = false

  validation {
    condition     = can(regex("^https?://[^/?#@[:space:]]+/?$", trimspace(var.cognee_url)))
    error_message = "Provide the Cognee HTTP or HTTPS origin, such as https://cognee.example.com."
  }
}

variable "public_url" {
  description = "Base URL published with the credentials. Defaults to cognee_url."
  type        = string
  default     = null

  validation {
    condition     = var.public_url == null || can(regex("^https?://[^/?#@[:space:]]+/?$", trimspace(var.public_url)))
    error_message = "Provide the public Cognee HTTP or HTTPS origin, such as https://cognee.example.com."
  }
}

variable "email" {
  description = "Email address and login username of the Cognee account to create."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$", trimspace(var.email)))
    error_message = "Provide a valid email address."
  }
}

variable "output" {
  description = "OpenBao KV v2 secret path for the credentials, such as onprem/dynamic/cognee-user."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^[^/[:space:]]+(/[^/[:space:]]+)+$", var.output))
    error_message = "Provide an OpenBao KV path such as onprem/dynamic/cognee-user."
  }
}
