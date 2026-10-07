variable "project_name" {
  description = "Name used for thesis resources"
  type        = string
  default     = "thesis-dr"
}

variable "instance_type" {
  description = "EC2 server size"
  type        = string
  default     = "c7i-flex.large"
}

variable "ubuntu_ami_id" {
  description = "Pinned Ubuntu image used by the existing thesis server"
  type        = string
  default     = "ami-00bf3d24573e7276a"
}

variable "worker_instance_type" {
  description = "EC2 worker size"
  type        = string
  default     = "t3.small"
}

variable "application_client_cidr" {
  description = "Laptop public IPv4 address allowed to access the application"
  type        = string

  validation {
    condition     = can(cidrnetmask(var.application_client_cidr)) && endswith(var.application_client_cidr, "/32")
    error_message = "Use a single IPv4 address with /32."
  }
}