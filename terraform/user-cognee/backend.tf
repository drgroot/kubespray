terraform {
  required_version = ">= 1.11.0"

  backend "s3" {
    skip_credentials_validation = true
    skip_metadata_api_check     = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
  }

  required_providers {
    random = {
      source  = "hashicorp/random"
      version = "3.9.1"
    }

    terracurl = {
      source  = "devops-rob/terracurl"
      version = "2.11.0"
    }

    vault = {
      source  = "hashicorp/vault"
      version = "5.14.0"
    }
  }
}

provider "vault" {
  skip_child_token = true
  auth_login_userpass {}
}
