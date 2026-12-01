terraform {
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.10"
    }
    time = {
      source  = "hashicorp/time"
      version = "~> 0.14"
    }
    null = {
      source  = "hashicorp/null"
      version = "~> 3.3"
    }
  }
  required_version = ">= 1.12.2"
}
