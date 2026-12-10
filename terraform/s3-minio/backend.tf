terraform {
  backend "s3" {
    skip_credentials_validation = true
    skip_metadata_api_check     = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
  }

  required_providers {
    minio = {
      source  = "aminueza/minio"
      version = "3.48.1"
    }

    random = {
      source  = "hashicorp/random"
      version = "3.9.1"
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
