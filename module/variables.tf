variable "vpc_id" {
  type = string
}

variable "subnet_ids" {
  type = list(string)
}

variable "lambda_role_arn" {
  type = string
}

variable "security_group_ids" {
  type = list(string)
}

variable "function_name_prefix" {
  type    = string
  default = "connectivity-test"
}

variable "runtime" {
  type    = string
  default = "python3.11"
}

variable "timeout" {
  type    = number
  default = 120
}

variable "tools_layer_arn" {
  description = "ARN of a Lambda layer containing mtr, traceroute, dig binaries (compiled for Amazon Linux 2023). Optional — tests will return errors if binaries are missing."
  type        = string
  default     = ""
}

variable "api_rate_limit" {
  description = "API Gateway requests per second per route"
  type        = number
  default     = 1
}

variable "api_burst_limit" {
  description = "API Gateway burst limit (concurrent spike)"
  type        = number
  default     = 2
}

variable "ca_bundle_ssm_param" {
  description = "SSM Parameter Store path for the internal CA bundle PEM. Change to match your naming convention."
  type        = string
  default     = "/connectivity-test/ca-bundle"
}
