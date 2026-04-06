output "ui_urls" {
  description = "UI URL per subnet across all regions — open any to run tests"
  value = merge(
    module.us_east_1.ui_urls,
    module.us_west_2.ui_urls,
    module.eu_west_1.ui_urls,
    module.ap_southeast_1.ui_urls,
  )
}

output "all_lambda_arns" {
  value = local.all_lambda_arns
}
