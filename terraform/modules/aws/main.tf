# Frappe stack on AWS: VPC + public subnet, security groups, key pair, Ubuntu 24.04 instances with
# encrypted gp3 root disks, an Elastic IP each, and optionally a Route 53 A record for the site.
#
# Traffic: SSH only from ssh_cidrs; 80/443 from anywhere on web servers; everything inside the VPC
# (MariaDB, Redis, NFS, socket.io between tiers). The Ansible roles add ufw rules on top.

terraform {
  required_version = ">= 1.10.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.0, < 7.0"
    }
  }
}

locals {
  subnet_cidr = cidrsubnet(var.network_cidr, 8, 0)
  zone        = var.zone != "" ? var.zone : data.aws_availability_zones.available.names[0]
  web_ports   = toset(["80", "443"])
}

data "aws_availability_zones" "available" {
  state = "available"
}

data "aws_ami" "ubuntu" {
  most_recent = true
  owners      = ["099720108477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*"]
  }
  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

resource "aws_vpc" "this" {
  cidr_block           = var.network_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = merge(var.tags, { Name = var.name })
}

resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id
  tags   = merge(var.tags, { Name = var.name })
}

resource "aws_subnet" "this" {
  vpc_id            = aws_vpc.this.id
  cidr_block        = local.subnet_cidr
  availability_zone = local.zone
  tags              = merge(var.tags, { Name = var.name })
}

resource "aws_route_table" "this" {
  vpc_id = aws_vpc.this.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }
  tags = merge(var.tags, { Name = var.name })
}

resource "aws_route_table_association" "this" {
  subnet_id      = aws_subnet.this.id
  route_table_id = aws_route_table.this.id
}

resource "aws_security_group" "base" {
  name        = "${var.name}-base"
  description = "Launchpad ${var.name}: SSH from allowed addresses, all traffic inside the VPC"
  vpc_id      = aws_vpc.this.id
  tags        = merge(var.tags, { Name = "${var.name}-base" })
}

resource "aws_vpc_security_group_ingress_rule" "ssh" {
  for_each          = toset(var.ssh_cidrs)
  security_group_id = aws_security_group.base.id
  description       = "SSH"
  cidr_ipv4         = each.value
  ip_protocol       = "tcp"
  from_port         = 22
  to_port           = 22
}

resource "aws_vpc_security_group_ingress_rule" "internal" {
  security_group_id = aws_security_group.base.id
  description       = "Inside the stack's network"
  cidr_ipv4         = var.network_cidr
  ip_protocol       = "-1"
}

resource "aws_vpc_security_group_egress_rule" "all" {
  security_group_id = aws_security_group.base.id
  description       = "Outbound (packages, Git, Launchpad agent reports)"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "-1"
}

resource "aws_security_group" "web" {
  name        = "${var.name}-web"
  description = "Launchpad ${var.name}: HTTP and HTTPS"
  vpc_id      = aws_vpc.this.id
  tags        = merge(var.tags, { Name = "${var.name}-web" })
}

resource "aws_vpc_security_group_ingress_rule" "web" {
  for_each          = local.web_ports
  security_group_id = aws_security_group.web.id
  description       = "HTTP/HTTPS"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = tonumber(each.value)
  to_port           = tonumber(each.value)
}

resource "aws_key_pair" "this" {
  key_name   = var.name
  public_key = var.ssh_public_key
  tags       = var.tags
}

resource "aws_instance" "server" {
  for_each = var.servers

  ami                    = data.aws_ami.ubuntu.id
  instance_type          = each.value.instance_type
  subnet_id              = aws_subnet.this.id
  key_name               = aws_key_pair.this.key_name
  vpc_security_group_ids = concat([aws_security_group.base.id], contains(each.value.roles, "web") ? [aws_security_group.web.id] : [])

  root_block_device {
    volume_size = each.value.disk_gb
    volume_type = "gp3"
    encrypted   = true
  }

  metadata_options {
    http_tokens = "required"
  }

  tags = merge(var.tags, { Name = each.key, "launchpad:roles" = join(",", each.value.roles) })

  lifecycle {
    # A newer Ubuntu image must not replace a running server.
    ignore_changes = [ami]
  }
}

resource "aws_eip" "server" {
  for_each = var.servers

  domain     = "vpc"
  instance   = aws_instance.server[each.key].id
  tags       = merge(var.tags, { Name = each.key })
  depends_on = [aws_internet_gateway.this]
}

data "aws_route53_zone" "this" {
  count        = var.dns_zone != "" ? 1 : 0
  name         = var.dns_zone
  private_zone = false
}

resource "aws_route53_record" "site" {
  count   = var.dns_zone != "" ? 1 : 0
  zone_id = data.aws_route53_zone.this[0].zone_id
  name    = var.dns_record
  type    = "A"
  ttl     = 300
  records = [aws_eip.server[var.web_server].public_ip]
}
