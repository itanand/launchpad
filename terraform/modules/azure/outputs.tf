output "servers" {
  description = "Hostname => VM id, public and private IP."
  value = {
    for k, vm in azurerm_linux_virtual_machine.server : k => {
      id         = vm.id
      public_ip  = azurerm_public_ip.server[k].ip_address
      private_ip = azurerm_network_interface.server[k].private_ip_address
    }
  }
}

output "dns_fqdn" {
  value = var.dns_zone != "" ? var.dns_record : ""
}
