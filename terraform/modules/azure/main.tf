# Frappe stack on Azure: resource group, VNet + subnet, NSG, a static Standard public IP and NIC per
# server, Ubuntu 24.04 VMs (SSH key only, Premium SSD OS disk), and optionally an Azure DNS A record.
#
# Traffic: SSH only from ssh_cidrs; 80/443 from anywhere to the web servers' application security
# group; Azure's default rules allow traffic inside the VNet (MariaDB, Redis, NFS, socket.io).

terraform {
  required_version = ">= 1.10.0"
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = ">= 5.0, < 6.0"
    }
  }
}

locals {
  subnet_cidr = cidrsubnet(var.network_cidr, 8, 0)
  web         = { for k, s in var.servers : k => s if contains(s.roles, "web") }
  dns_name    = var.dns_record == var.dns_zone ? "@" : trimsuffix(var.dns_record, ".${var.dns_zone}")
}

resource "azurerm_resource_group" "this" {
  name     = "${var.name}-rg"
  location = var.region
  tags     = var.tags
}

resource "azurerm_virtual_network" "this" {
  name                = "${var.name}-vnet"
  location            = azurerm_resource_group.this.location
  resource_group_name = azurerm_resource_group.this.name
  address_space       = [var.network_cidr]
  tags                = var.tags
}

resource "azurerm_subnet" "this" {
  name                 = "${var.name}-subnet"
  resource_group_name  = azurerm_resource_group.this.name
  virtual_network_name = azurerm_virtual_network.this.name
  address_prefixes     = [local.subnet_cidr]
}

resource "azurerm_application_security_group" "web" {
  name                = "${var.name}-web"
  location            = azurerm_resource_group.this.location
  resource_group_name = azurerm_resource_group.this.name
  tags                = var.tags
}

resource "azurerm_network_security_group" "this" {
  name                = "${var.name}-nsg"
  location            = azurerm_resource_group.this.location
  resource_group_name = azurerm_resource_group.this.name
  tags                = var.tags
}

resource "azurerm_network_security_rule" "ssh" {
  name                        = "ssh"
  priority                    = 100
  direction                   = "Inbound"
  access                      = "Allow"
  protocol                    = "Tcp"
  source_port_range           = "*"
  destination_port_range      = "22"
  source_address_prefixes     = var.ssh_cidrs
  destination_address_prefix  = "*"
  resource_group_name         = azurerm_resource_group.this.name
  network_security_group_name = azurerm_network_security_group.this.name
}

resource "azurerm_network_security_rule" "web" {
  name                                       = "web"
  priority                                   = 110
  direction                                  = "Inbound"
  access                                     = "Allow"
  protocol                                   = "Tcp"
  source_port_range                          = "*"
  destination_port_ranges                    = ["80", "443"]
  source_address_prefix                      = "*"
  destination_application_security_group_ids = [azurerm_application_security_group.web.id]
  resource_group_name                        = azurerm_resource_group.this.name
  network_security_group_name                = azurerm_network_security_group.this.name
}

resource "azurerm_subnet_network_security_group_association" "this" {
  subnet_id                 = azurerm_subnet.this.id
  network_security_group_id = azurerm_network_security_group.this.id
}

resource "azurerm_public_ip" "server" {
  for_each            = var.servers
  name                = "${each.key}-ip"
  location            = azurerm_resource_group.this.location
  resource_group_name = azurerm_resource_group.this.name
  allocation_method   = "Static"
  sku                 = "Standard"
  tags                = var.tags
}

resource "azurerm_network_interface" "server" {
  for_each            = var.servers
  name                = "${each.key}-nic"
  location            = azurerm_resource_group.this.location
  resource_group_name = azurerm_resource_group.this.name
  tags                = var.tags

  ip_configuration {
    name                          = "primary"
    subnet_id                     = azurerm_subnet.this.id
    private_ip_address_allocation = "Dynamic"
    public_ip_address_id          = azurerm_public_ip.server[each.key].id
  }
}

resource "azurerm_network_interface_application_security_group_association" "web" {
  for_each                      = local.web
  network_interface_id          = azurerm_network_interface.server[each.key].id
  application_security_group_id = azurerm_application_security_group.web.id
}

resource "azurerm_linux_virtual_machine" "server" {
  for_each                        = var.servers
  name                            = each.key
  computer_name                   = each.key
  location                        = azurerm_resource_group.this.location
  resource_group_name             = azurerm_resource_group.this.name
  size                            = each.value.instance_type
  admin_username                  = var.ssh_user
  disable_password_authentication = true
  network_interface_ids           = [azurerm_network_interface.server[each.key].id]
  tags                            = merge(var.tags, { "launchpad-roles" = join(",", each.value.roles) })

  admin_ssh_key {
    username   = var.ssh_user
    public_key = var.ssh_public_key
  }

  os_disk {
    caching              = "ReadWrite"
    storage_account_type = "Premium_LRS"
    disk_size_gb         = each.value.disk_gb
  }

  source_image_reference {
    publisher = "Canonical"
    offer     = "ubuntu-24_04-lts"
    sku       = "server"
    version   = "latest"
  }
}

resource "azurerm_dns_a_record" "site" {
  count               = var.dns_zone != "" ? 1 : 0
  name                = local.dns_name
  zone_name           = var.dns_zone
  resource_group_name = var.dns_zone_ref
  ttl                 = 300
  records             = [azurerm_public_ip.server[var.web_server].ip_address]
}
