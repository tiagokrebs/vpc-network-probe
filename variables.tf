variable "regions" {
  description = "Map of AWS region to VPC/subnet/IAM config. Add or remove regions as needed."
  type = map(object({
    vpc_id             = string
    subnet_ids         = list(string)
    lambda_role_arn    = string
    security_group_ids = list(string)
  }))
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
  description = "Lambda layer ARN with mtr and traceroute binaries (Amazon Linux 2023). Optional."
  type        = string
  default     = ""
}

variable "ca_bundle_ssm_param" {
  description = "SSM Parameter Store path for internal CA bundle PEM. Optional."
  type        = string
  default     = "/connectivity-test/ca-bundle"
}
