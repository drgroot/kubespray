terraform {
  required_providers {
    hcloud = {
      source  = "hetznercloud/hcloud"
      version = "1.72.0"
    }
  }
  required_version = ">= 0.14"
}
