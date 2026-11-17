# Frappe stack on Google Cloud: custom VPC + subnet, firewall rules, a static external address per
# server, Ubuntu 24.04 instances (balanced PD, Shielded VM, project SSH keys blocked), and optionally a
# Cloud DNS A record.
#
# Traffic: SSH only from ssh_cidrs; 80/443 from anywhere to web-tagged instances; everything inside
# the stack's network (MariaDB, Redis, NFS, socket.io).

terraform {
  required_version = ">= 1.10.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 8.0, < 9.0"
    }
  }
}

data "google_compute_zones" "available" {
  project = var.project
  region  = var.region
  status  = "UP"
}

locals {
  subnet_cidr = cidrsubnet(var.network_cidr, 8, 0)
  zone        = var.zone != "" ? var.zone : data.google_compute_zones.available.names[0]
  tag         = var.name
  web_tag     = "${var.name}-web"
}

resource "google_compute_network" "this" {
  project                 = var.project
  name                    = var.name
  auto_create_subnetworks = false
}

resource "google_compute_subnetwork" "this" {
  project       = var.project
  name          = "${var.name}-subnet"
  region        = var.region
  network       = google_compute_network.this.id
  ip_cidr_range = local.subnet_cidr
}

resource "google_compute_firewall" "ssh" {
  project       = var.project
  name          = "${var.name}-ssh"
  network       = google_compute_network.this.id
  source_ranges = var.ssh_cidrs
  target_tags   = [local.tag]

  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
}

resource "google_compute_firewall" "internal" {
  project       = var.project
  name          = "${var.name}-internal"
  network       = google_compute_network.this.id
  source_ranges = [var.network_cidr]
  target_tags   = [local.tag]

  allow {
    protocol = "all"
  }
}

resource "google_compute_firewall" "web" {
  project       = var.project
  name          = "${var.name}-web"
  network       = google_compute_network.this.id
  source_ranges = ["0.0.0.0/0"]
  target_tags   = [local.web_tag]

  allow {
    protocol = "tcp"
    ports    = ["80", "443"]
  }
}

resource "google_compute_address" "server" {
  for_each = var.servers
  project  = var.project
  name     = "${each.key}-ip"
  region   = var.region
}

resource "google_compute_instance" "server" {
  for_each     = var.servers
  project      = var.project
  name         = each.key
  zone         = local.zone
  machine_type = each.value.instance_type
  tags         = contains(each.value.roles, "web") ? [local.tag, local.web_tag] : [local.tag]
  labels       = merge(var.tags, { launchpad-roles = join("_", each.value.roles) })

  boot_disk {
    initialize_params {
      image = "ubuntu-os-cloud/ubuntu-2404-lts-amd64"
      size  = each.value.disk_gb
      type  = "pd-balanced"
    }
  }

  network_interface {
    subnetwork = google_compute_subnetwork.this.id
    access_config {
      nat_ip = google_compute_address.server[each.key].address
    }
  }

  metadata = {
    ssh-keys               = "${var.ssh_user}:${var.ssh_public_key}"
    block-project-ssh-keys = "true"
  }

  shielded_instance_config {
    enable_secure_boot = true
  }

  lifecycle {
    # A newer Ubuntu image must not replace a running server.
    ignore_changes = [boot_disk[0].initialize_params[0].image]
  }
}

resource "google_dns_record_set" "site" {
  count        = var.dns_zone != "" ? 1 : 0
  project      = var.project
  managed_zone = var.dns_zone_ref
  name         = "${var.dns_record}."
  type         = "A"
  ttl          = 300
  rrdatas      = [google_compute_address.server[var.web_server].address]
}
