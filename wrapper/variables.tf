variable "infra_module_source" {
  description = "Source path or Artifactory URL for the infra module."
  type        = string
}

variable "function_name_prefix" {
  type    = string
  default = "connectivity-test"
}

variable "tools_layer_arn" {
  type    = string
  default = ""
}

variable "ca_bundle_ssm_param" {
  type    = string
  default = "/connectivity-test/ca-bundle"
}
