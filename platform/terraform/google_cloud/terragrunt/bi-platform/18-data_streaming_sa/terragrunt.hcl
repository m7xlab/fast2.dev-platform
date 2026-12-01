terraform {
  source = "${include.root.locals.module_base}google_cloud/deploy_sa${include.root.locals.module_ref}"
}

include "root" {
  path = find_in_parent_folders("root.hcl")
  expose = true
}

dependencies {
  paths = ["../01-create-project", "../02-enable-apis"]
}

inputs = {
  project  = include.root.locals.project
  sa_names = ["data-streaming-sa"]
  generate_keys_for_sa = true
  sa_display_name = "Data Streaming Service Account"
  output_path = get_terragrunt_dir()
  project_roles = [
    "${include.root.locals.project}=>roles/bigquery.dataEditor",
    "${include.root.locals.project}=>roles/bigquery.jobUser"
  ]
}
