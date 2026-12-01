terraform {
  source = "${include.root.locals.module_base}google_cloud/enable_apis${include.root.locals.module_ref}"
}

include "root" {
  path = find_in_parent_folders("root.hcl")
  expose = true
}

dependencies {
  paths = ["../01-create-project"]
}

dependency "project" {
  config_path = "../01-create-project"
  skip_outputs = false
  mock_outputs = {
    project_id = "fake-vpc-id"
  }
}

inputs = {
  project = dependency.project.outputs.project_id
  enable_services = include.root.locals.enable_services
}
