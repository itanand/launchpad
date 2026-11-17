# Same interface in every provider module (aws, azure, gcp). Launchpad writes these values to
# terraform.tfvars.json; nothing else in the configuration is generated.

variable "name" {
  description = "Prefix for every resource (the stack name)."
  type        = string
}

variable "project" {
  description = "Google Cloud project id."
  type        = string
}

variable "region" {
  type = string
}

variable "zone" {
  description = "Availability zone. Empty: the region's first available zone."
  type        = string
  default     = ""
}

variable "network_cidr" {
  description = "Private network for the stack. Servers get addresses from its first /24."
  type        = string
}

variable "ssh_cidrs" {
  description = "Addresses allowed to reach SSH (Launchpad and the engineers)."
  type        = list(string)
}

variable "ssh_user" {
  type    = string
  default = "ubuntu"
}

variable "ssh_public_key" {
  description = "The client's Launchpad ed25519 public key."
  type        = string
}

variable "servers" {
  description = "Hostname => roles, instance type and root disk size."
  type = map(object({
    roles         = list(string)
    instance_type = string
    disk_gb       = number
  }))
}

variable "tags" {
  description = "Applied as labels: lowercase letters, digits, - and _ only (Launchpad cleans them)."
  type        = map(string)
  default     = {}
}

variable "dns_zone" {
  description = "Public DNS zone to add the site's A record to. Empty: no DNS record."
  type        = string
  default     = ""
}

variable "dns_zone_ref" {
  description = "Name of the Cloud DNS managed zone (not its domain)."
  type        = string
  default     = ""
}

variable "dns_record" {
  description = "The site's fully qualified name, inside dns_zone."
  type        = string
  default     = ""
}

variable "web_server" {
  description = "Hostname of the server that serves the site (gets the DNS record)."
  type        = string
  default     = ""
}
