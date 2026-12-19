# The tokens are in the secret manager (see main.tf). These only say where to look, for the workflows' variables.
output "cp_api_url" {
  value = "https://cp-api.${local.domain}"
}

output "prom_url" {
  value = "https://prom.${local.domain}"
}

output "secret_names" {
  value = sort(nonsensitive(keys(local.stored)))
}

output "vm" {
  value = google_compute_instance.cp.name
}
