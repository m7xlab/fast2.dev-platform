terraform {
  source = "${include.root.locals.module_base}google_cloud/cpu_quota${include.root.locals.module_ref}"
}

include "root" {
  path = find_in_parent_folders("root.hcl")
  expose = true
}

dependencies {
  paths = ["../01-create-project", "../02-enable-apis"]
}

dependency "project" {
  config_path = "../01-create-project"
  skip_outputs = false
  mock_outputs = {
    project_id = "fake-vpc-id"
  }
}

inputs = {
  project        = dependency.project.outputs.project_id
  machine_type   = include.root.locals.gke_machine_type
  max_node_count = include.root.locals.max_node_count
  contact_email  = include.root.locals.quota_contact_email
}
