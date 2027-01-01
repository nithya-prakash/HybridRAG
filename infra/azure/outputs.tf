output "url" {
  description = "The public demo"
  value       = "https://${azurerm_container_app.demo.ingress[0].fqdn}"
}
