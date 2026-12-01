terraform {
  source = "${include.root.locals.module_base}google_cloud/create-ou-folder${include.root.locals.module_ref}"
}

include "root" {
  path = find_in_parent_folders("root.hcl")
  expose = true
}

inputs = {
  parent_folder = include.root.locals.parent_folder
  customer_folder_names = include.root.locals.customer_folder_names
  deployer_member = include.root.locals.deployer_member
  all_folder_admins = include.root.locals.deployer_member
}
