terraform {
  source = "git::https://github.com/terraform-aws-modules/terraform-aws-iam.git//modules/iam-role-for-service-accounts-eks?ref=v5.44.0"
}

include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

dependencies {
  paths = ["../02-eks-cluster"]
}

dependency "eks" {
  config_path  = "../02-eks-cluster"
  skip_outputs = false
  mock_outputs = {
    eks_oidc_provider_arn = "arn:aws:iam::000000000000:oidc-provider/mock"
  }
}

inputs = {
  role_name = "${include.root.locals.cluster_name}-cert-manager"

  attach_cert_manager_policy    = true
  cert_manager_hosted_zone_arns = ["arn:aws:route53:::hostedzone/*"]

  oidc_providers = {
    main = {
      provider_arn               = dependency.eks.outputs.eks_oidc_provider_arn
      namespace_service_accounts = ["cert-manager:cert-manager"]
    }
  }
}
