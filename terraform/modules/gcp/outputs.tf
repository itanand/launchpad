output "servers" {
  description = "Hostname => instance id, public and private IP."
  value = {
    for k, i in google_compute_instance.server : k => {
      id         = i.id
      public_ip  = google_compute_address.server[k].address
      private_ip = i.network_interface[0].network_ip
    }
  }
}

output "dns_fqdn" {
  value = var.dns_zone != "" ? var.dns_record : ""
}
