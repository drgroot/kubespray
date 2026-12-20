terraform {
  required_version = ">= 1.11.0"

  backend "s3" {
    skip_credentials_validation = true
    skip_metadata_api_check     = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
  }

  required_providers {
    coderd = {
      source  = "coder/coderd"
      version = "0.0.31"
    }

    restful = {
      source  = "magodo/restful"
      version = "0.26.0"
    }

    time = {
      source  = "hashicorp/time"
      version = "0.14.2"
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
