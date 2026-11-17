# Root configuration (Launchpad). Static: only terraform.tfvars.json and backend.hcl are generated per
# stack. State lives in the client's own account; run:
#   terraform init -backend-config=backend.hcl && terraform plan -out=tfplan && terraform apply tfplan

terraform {
  required_version = ">= 1.10.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.71.0"
    }
  }
  backend "s3" {}
}

provider "aws" {
  region = var.region
  default_tags {
    tags = var.tags
  }
}

module "frappe" {
  source = "./modules/frappe_stack"

  name           = var.name
  region         = var.region
  zone           = var.zone
  network_cidr   = var.network_cidr
  ssh_cidrs      = var.ssh_cidrs
  ssh_user       = var.ssh_user
  ssh_public_key = var.ssh_public_key
  servers        = var.servers
  tags           = var.tags
  dns_zone       = var.dns_zone
  dns_zone_ref   = var.dns_zone_ref
  dns_record     = var.dns_record
  web_server     = var.web_server
}

output "servers" {
  value = module.frappe.servers
}

output "dns_fqdn" {
  value = module.frappe.dns_fqdn
}
