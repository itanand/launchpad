output "servers" {
  description = "Hostname => instance id, public and private IP."
  value = {
    for k, i in aws_instance.server : k => {
      id         = i.id
      public_ip  = aws_eip.server[k].public_ip
      private_ip = i.private_ip
    }
  }
}

output "dns_fqdn" {
  value = var.dns_zone != "" ? var.dns_record : ""
}
