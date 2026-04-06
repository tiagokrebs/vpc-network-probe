# ---------------------------------------------------------------------------
# Wrapper — feeds your infra module outputs into the connectivity-test module
# Adjust attribute names to match your infra module's actual output keys
# ---------------------------------------------------------------------------

module "infra" {
  source = var.infra_module_source
  # pass any variables your infra module requires here
}

module "connectivity_test" {
  source = "../"  # path to the connectivity-test root

  regions = {
    "us-east-1" = {
      vpc_id             = module.infra.us_east_1.vpc_id
      subnet_ids         = module.infra.us_east_1.subnet_ids
      lambda_role_arn    = module.infra.us_east_1.lambda_role_arn
      security_group_ids = module.infra.us_east_1.security_group_ids
    }
    "us-west-2" = {
      vpc_id             = module.infra.us_west_2.vpc_id
      subnet_ids         = module.infra.us_west_2.subnet_ids
      lambda_role_arn    = module.infra.us_west_2.lambda_role_arn
      security_group_ids = module.infra.us_west_2.security_group_ids
    }
    "eu-west-1" = {
      vpc_id             = module.infra.eu_west_1.vpc_id
      subnet_ids         = module.infra.eu_west_1.subnet_ids
      lambda_role_arn    = module.infra.eu_west_1.lambda_role_arn
      security_group_ids = module.infra.eu_west_1.security_group_ids
    }
    "eu-central-1" = {
      vpc_id             = module.infra.eu_central_1.vpc_id
      subnet_ids         = module.infra.eu_central_1.subnet_ids
      lambda_role_arn    = module.infra.eu_central_1.lambda_role_arn
      security_group_ids = module.infra.eu_central_1.security_group_ids
    }
  }

  function_name_prefix = var.function_name_prefix
  tools_layer_arn      = var.tools_layer_arn
  ca_bundle_ssm_param  = var.ca_bundle_ssm_param
}
