terraform {
  backend "s3" {
    skip_credentials_validation = true
    skip_metadata_api_check     = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
  }

  required_providers {
    vault = {
      source  = "hashicorp/vault"
      version = "5.14.0"
    }

    b2 = {
      source  = "Backblaze/b2"
      version = "0.15.0"
    }

    time = {
      source  = "hashicorp/time"
      version = "0.14.2"
    }
  }
}

provider "vault" {
  skip_child_token = true
  auth_login_userpass {}
}
