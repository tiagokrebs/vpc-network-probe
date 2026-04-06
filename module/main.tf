data "aws_region" "current" {}

locals {
  subnet_function_names = {
    for subnet_id in var.subnet_ids :
    subnet_id => "${var.function_name_prefix}-${subnet_id}"
  }
}

# ---------------------------------------------------------------------------
# Package Lambda code + dependencies
# ---------------------------------------------------------------------------

resource "null_resource" "pip_install" {
  triggers = {
    requirements = filemd5("${path.module}/../requirements.txt")
    lambda_code  = filemd5("${path.module}/../lambda.py")
  }

  provisioner "local-exec" {
    command = <<EOT
      rm -rf ${path.module}/../package
      mkdir -p ${path.module}/../package
      pip install -r ${path.module}/../requirements.txt -t ${path.module}/../package --quiet
      cp ${path.module}/../lambda.py ${path.module}/../package/lambda.py
    EOT
  }
}

data "archive_file" "lambda_zip" {
  type        = "zip"
  source_dir  = "${path.module}/../package"
  output_path = "${path.module}/../lambda.zip"

  depends_on = [null_resource.pip_install]
}

# ---------------------------------------------------------------------------
# One Lambda per subnet — PEER_LAMBDA_ARNS patched from root after all regions
# ---------------------------------------------------------------------------

resource "aws_lambda_function" "connectivity_test" {
  for_each = local.subnet_function_names

  function_name    = each.value
  filename         = data.archive_file.lambda_zip.output_path
  source_code_hash = data.archive_file.lambda_zip.output_base64sha256
  role             = var.lambda_role_arn
  handler          = "lambda.handler"
  runtime          = var.runtime
  timeout          = var.timeout

  vpc_config {
    subnet_ids         = [each.key]
    security_group_ids = var.security_group_ids
  }

  environment {
    variables = {
      MY_REGION            = data.aws_region.current.name
      MY_VPC_ID            = var.vpc_id
      MY_SUBNET_ID         = each.key
      PEER_LAMBDA_ARNS     = ""
      CA_BUNDLE_SSM_PARAM  = var.ca_bundle_ssm_param
    }
  }

  layers = var.tools_layer_arn != "" ? [var.tools_layer_arn] : []

  depends_on = [data.archive_file.lambda_zip]
}

# ---------------------------------------------------------------------------
# IAM: allow Lambda to invoke peers (cross-region ARNs added from root)
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "lambda_invoke_peers" {
  statement {
    effect    = "Allow"
    actions   = ["lambda:InvokeFunction"]
    resources = ["arn:aws:lambda:*:*:function:${var.function_name_prefix}-*"]
  }

  statement {
    effect    = "Allow"
    actions   = ["ec2:DescribeSubnets", "ec2:DescribeVpcs"]
    resources = ["*"]
  }

  statement {
    effect    = "Allow"
    actions   = ["ssm:GetParameter"]
    resources = ["arn:aws:ssm:*:*:parameter${var.ca_bundle_ssm_param}"]
  }
}

resource "aws_iam_policy" "lambda_invoke_peers" {
  name   = "${var.function_name_prefix}-invoke-peers"
  policy = data.aws_iam_policy_document.lambda_invoke_peers.json
}

resource "aws_iam_role_policy_attachment" "lambda_invoke_peers" {
  role       = split("/", var.lambda_role_arn)[1]
  policy_arn = aws_iam_policy.lambda_invoke_peers.arn
}

# ---------------------------------------------------------------------------
# API Gateway v2
# ---------------------------------------------------------------------------

resource "aws_apigatewayv2_api" "this" {
  name          = "${var.function_name_prefix}-api"
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "this" {
  for_each = aws_lambda_function.connectivity_test

  api_id                 = aws_apigatewayv2_api.this.id
  integration_type       = "AWS_PROXY"
  integration_uri        = each.value.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "get" {
  for_each = aws_lambda_function.connectivity_test

  api_id    = aws_apigatewayv2_api.this.id
  route_key = "GET /${each.key}"
  target    = "integrations/${aws_apigatewayv2_integration.this[each.key].id}"
}

resource "aws_apigatewayv2_route" "post" {
  for_each = aws_lambda_function.connectivity_test

  api_id    = aws_apigatewayv2_api.this.id
  route_key = "POST /${each.key}"
  target    = "integrations/${aws_apigatewayv2_integration.this[each.key].id}"
}

resource "aws_apigatewayv2_stage" "this" {
  api_id      = aws_apigatewayv2_api.this.id
  name        = "$default"
  auto_deploy = true

  default_route_settings {
    throttling_rate_limit  = var.api_rate_limit
    throttling_burst_limit = var.api_burst_limit
  }
}

resource "aws_lambda_permission" "apigw" {
  for_each = aws_lambda_function.connectivity_test

  statement_id  = "AllowAPIGateway-${each.key}"
  action        = "lambda:InvokeFunction"
  function_name = each.value.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.this.execution_arn}/*/*/${each.key}"
}
