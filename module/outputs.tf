output "lambda_arns" {
  value = {
    for subnet_id, fn in aws_lambda_function.connectivity_test :
    subnet_id => fn.arn
  }
}

output "lambda_function_names" {
  value = {
    for subnet_id, fn in aws_lambda_function.connectivity_test :
    subnet_id => fn.function_name
  }
}

output "ui_urls" {
  value = {
    for subnet_id in var.subnet_ids :
    subnet_id => "${aws_apigatewayv2_stage.this.invoke_url}/${subnet_id}"
  }
}
