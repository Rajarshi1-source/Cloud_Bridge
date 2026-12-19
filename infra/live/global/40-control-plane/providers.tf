provider "cloudflare" {
  # CLOUDFLARE_API_TOKEN. On top of the traffic stack's scope: Account: Cloudflare Tunnel Edit, Zone: DNS Edit.
}

provider "google" {
  project = var.gcp_project_id
  region  = var.region
}
