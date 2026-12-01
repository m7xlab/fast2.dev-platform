
terraform {
  source = "${include.root.locals.module_base}google_cloud/external-ip${include.root.locals.module_ref}"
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
 name_prefix = "traefik"
 project     = dependency.project.outputs.project_id
 output_path = get_terragrunt_dir()
}
