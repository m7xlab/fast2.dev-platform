terraform {
  required_version = ">= 1.12.2"

  required_providers {
    talos = {
      source  = "siderolabs/talos"
      version = "~> 0.12"
    }
    local = {
      source  = "hashicorp/local"
      version = "~> 2.5"
    }
    terraform = {
      source = "terraform.io/builtin/terraform"
    }
  }
}
