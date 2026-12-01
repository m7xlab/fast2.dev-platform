terraform {
  source = "${include.root.locals.module_base}aws_cloud/eks${include.root.locals.module_ref}"
}

include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

dependencies {
  paths = ["../01-apps-vpc"]
}

dependency "vpc" {
  config_path  = "../01-apps-vpc"
  skip_outputs = false
  mock_outputs = {
    vpc_id          = "vpc-00000000000000000"
    private_subnets = ["subnet-00000000000000000", "subnet-11111111111111111", "subnet-22222222222222222"]
  }
}

inputs = {
  region                               = include.root.locals.region
  vpc_id                               = dependency.vpc.outputs.vpc_id
  subnet_ids                           = dependency.vpc.outputs.private_subnets
  cluster_name                         = include.root.locals.cluster_name
  cluster_version                      = include.root.locals.cluster_version
  eks_managed_node_groups              = include.root.locals.eks_managed_node_groups
  cluster_endpoint_public_access       = true
  cluster_endpoint_public_access_cidrs = include.root.locals.cluster_endpoint_public_access_cidrs
}
