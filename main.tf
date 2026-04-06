terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

# ---------------------------------------------------------------------------
# Providers — one per region
# Extend or reduce this list to match var.regions keys
# ---------------------------------------------------------------------------

provider "aws" {
  alias  = "us_east_1"
  region = "us-east-1"
}

provider "aws" {
  alias  = "us_west_2"
  region = "us-west-2"
}

provider "aws" {
  alias  = "eu_west_1"
  region = "eu-west-1"
}

provider "aws" {
  alias  = "eu_central_1"
  region = "eu-central-1"
}

# ---------------------------------------------------------------------------
# Module calls — one per region, inputs from var.regions
# Add or remove blocks to match your region count
# ---------------------------------------------------------------------------

module "us_east_1" {
  source    = "./module"
  providers = { aws = aws.us_east_1 }

  vpc_id               = var.regions["us-east-1"].vpc_id
  subnet_ids           = var.regions["us-east-1"].subnet_ids
  lambda_role_arn      = var.regions["us-east-1"].lambda_role_arn
  security_group_ids   = var.regions["us-east-1"].security_group_ids
  function_name_prefix = var.function_name_prefix
  runtime              = var.runtime
  timeout              = var.timeout
  tools_layer_arn      = var.tools_layer_arn
  ca_bundle_ssm_param  = var.ca_bundle_ssm_param
}

module "us_west_2" {
  source    = "./module"
  providers = { aws = aws.us_west_2 }

  vpc_id               = var.regions["us-west-2"].vpc_id
  subnet_ids           = var.regions["us-west-2"].subnet_ids
  lambda_role_arn      = var.regions["us-west-2"].lambda_role_arn
  security_group_ids   = var.regions["us-west-2"].security_group_ids
  function_name_prefix = var.function_name_prefix
  runtime              = var.runtime
  timeout              = var.timeout
  tools_layer_arn      = var.tools_layer_arn
  ca_bundle_ssm_param  = var.ca_bundle_ssm_param
}

module "eu_west_1" {
  source    = "./module"
  providers = { aws = aws.eu_west_1 }

  vpc_id               = var.regions["eu-west-1"].vpc_id
  subnet_ids           = var.regions["eu-west-1"].subnet_ids
  lambda_role_arn      = var.regions["eu-west-1"].lambda_role_arn
  security_group_ids   = var.regions["eu-west-1"].security_group_ids
  function_name_prefix = var.function_name_prefix
  runtime              = var.runtime
  timeout              = var.timeout
  tools_layer_arn      = var.tools_layer_arn
  ca_bundle_ssm_param  = var.ca_bundle_ssm_param
}

module "eu_central_1" {
  source    = "./module"
  providers = { aws = aws.eu_central_1 }

  vpc_id               = var.regions["eu-central-1"].vpc_id
  subnet_ids           = var.regions["eu-central-1"].subnet_ids
  lambda_role_arn      = var.regions["eu-central-1"].lambda_role_arn
  security_group_ids   = var.regions["eu-central-1"].security_group_ids
  function_name_prefix = var.function_name_prefix
  runtime              = var.runtime
  timeout              = var.timeout
  tools_layer_arn      = var.tools_layer_arn
  ca_bundle_ssm_param  = var.ca_bundle_ssm_param
}

# ---------------------------------------------------------------------------
# All Lambda ARNs — collected after all modules apply
# ---------------------------------------------------------------------------

locals {
  all_lambda_arns = merge(
    module.us_east_1.lambda_arns,
    module.us_west_2.lambda_arns,
    module.eu_west_1.lambda_arns,
    module.eu_central_1.lambda_arns,
  )

  all_function_names = merge(
    module.us_east_1.lambda_function_names,
    module.us_west_2.lambda_function_names,
    module.eu_west_1.lambda_function_names,
    module.eu_central_1.lambda_function_names,
  )
}

# ---------------------------------------------------------------------------
# Patch PEER_LAMBDA_ARNS on every Lambda with all peers (cross-region)
# ---------------------------------------------------------------------------

resource "null_resource" "patch_peer_arns" {
  for_each = local.all_lambda_arns

  triggers = {
    all_arns = join(",", values(local.all_lambda_arns))
  }

  provisioner "local-exec" {
    command = <<EOT
PEER_ARNS="${join(",", [for subnet_id, arn in local.all_lambda_arns : arn if subnet_id != each.key])}"
REGION=$(echo "${each.value}" | cut -d: -f4)
VARS=$(aws lambda get-function-configuration   --function-name ${local.all_function_names[each.key]}   --region $REGION   --query 'Environment.Variables'   --output json)
MY_SUBNET=$(echo $VARS | python3 -c "import sys,json; print(json.load(sys.stdin).get('MY_SUBNET_ID',''))")
MY_REGION=$(echo $VARS | python3 -c "import sys,json; print(json.load(sys.stdin).get('MY_REGION',''))")
VPC_ID=$(echo $VARS | python3 -c "import sys,json; print(json.load(sys.stdin).get('MY_VPC_ID',''))")
aws lambda update-function-configuration   --function-name ${local.all_function_names[each.key]}   --region $REGION   --environment "Variables={MY_REGION=$MY_REGION,MY_VPC_ID=$VPC_ID,MY_SUBNET_ID=$MY_SUBNET,PEER_LAMBDA_ARNS=$PEER_ARNS}"
EOT
  }

  depends_on = [
    module.us_east_1,
    module.us_west_2,
    module.eu_west_1,
    module.eu_central_1,
  ]
}
