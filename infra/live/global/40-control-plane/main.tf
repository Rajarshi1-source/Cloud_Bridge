# The control plane's VM: off the request path, and with no inbound port at all. cloudflared dials out to Cloudflare,
# and Access decides who gets through it. Terraform creates the VM and the tags; Ansible (role control_plane) finds
# it by label and configures it, as for the budget cells.

locals {
  domain = yamldecode(file("${path.module}/../../../../gitops/global/values.yaml")).domain
  labels = {
    cb-cell         = "control-plane"
    cb-cloud        = "gcp"
    cb-env          = "global"
    cb-ansible-role = "control_plane"
    managed-by      = "terraform"
  }
  # Only the two paths each caller needs, and the dashboard. cloudflared answers 404 to anything else.
  routes = [
    { hostname = "metrics.${local.domain}", path = "^/api/v1/write$", service = "http://prometheus:9090" },
    { hostname = "prom.${local.domain}", path = "^/api/v1/query$", service = "http://prometheus:9090" },
    { hostname = "cp-api.${local.domain}", path = null, service = "http://control-plane-api:8010" },
    { hostname = "cp.${local.domain}", path = null, service = "http://dashboard:3001" },
  ]
  # One service token per caller, so one leak or rotation doesn't touch the others.
  token_hosts = {
    metrics-writer = "metrics.${local.domain}" # the cells' Prometheus agents
    prom-reader    = "prom.${local.domain}"    # a drill's or a ring promotion's runner, and a cell's canary analysis
    cp-client      = "cp-api.${local.domain}"  # the same runners, and the parity check
  }
  stored = merge(
    { for name, token in cloudflare_zero_trust_access_service_token.caller : "cb-cp-${name}" => jsonencode({ client_id = token.client_id, client_secret = token.client_secret }) },
    { cb-cp-tunnel = data.cloudflare_zero_trust_tunnel_cloudflared_token.cp.token },
  )
}

# ---- Network: no inbound rule except IAP's SSH, which is how Ansible connects

resource "google_compute_network" "cp" {
  project                 = var.gcp_project_id
  name                    = "cb-control-plane"
  auto_create_subnetworks = false
}

resource "google_compute_subnetwork" "cp" {
  project       = var.gcp_project_id
  name          = "cb-control-plane"
  network       = google_compute_network.cp.id
  region        = var.region
  ip_cidr_range = "10.60.0.0/24"
}

resource "google_compute_firewall" "iap_ssh" {
  project       = var.gcp_project_id
  name          = "cb-control-plane-iap-ssh"
  network       = google_compute_network.cp.id
  source_ranges = ["35.235.240.0/20"] # IAP TCP forwarding
  target_tags   = ["cb-control-plane"]
  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
}

resource "google_service_account" "vm" {
  project      = var.gcp_project_id
  account_id   = "cb-control-plane-vm"
  display_name = "CloudBridge control-plane VM"
}

resource "google_compute_instance" "cp" {
  project      = var.gcp_project_id
  name         = "cb-control-plane"
  zone         = "${var.region}-a"
  machine_type = var.machine_type
  tags         = ["cb-control-plane"]
  labels       = local.labels

  boot_disk {
    initialize_params {
      image = "ubuntu-os-cloud/ubuntu-2404-lts-amd64"
      size  = 30
      type  = "pd-balanced"
    }
  }

  network_interface {
    subnetwork = google_compute_subnetwork.cp.id
    # A public address for dialling out to Cloudflare, without paying for Cloud NAT. Nothing can dial in: the
    # only ingress rule above admits IAP's SSH range.
    #trivy:ignore:gcp-0031
    access_config {}
  }

  service_account {
    email  = google_service_account.vm.email
    scopes = ["https://www.googleapis.com/auth/cloud-platform"]
  }

  shielded_instance_config {
    enable_secure_boot = true
  }

  metadata = {
    enable-oslogin = "TRUE"
  }

  lifecycle {
    prevent_destroy = true # the drill history and the ledger live on this disk
    ignore_changes  = [boot_disk[0].initialize_params[0].image]
  }
}

# ---- Tunnel: the VM dials out, and these hostnames are all it serves

resource "cloudflare_zero_trust_tunnel_cloudflared" "cp" {
  account_id = var.account_id
  name       = "cb-control-plane"
  config_src = "cloudflare"
}

data "cloudflare_zero_trust_tunnel_cloudflared_token" "cp" {
  account_id = var.account_id
  tunnel_id  = cloudflare_zero_trust_tunnel_cloudflared.cp.id
}

resource "cloudflare_zero_trust_tunnel_cloudflared_config" "cp" {
  account_id = var.account_id
  tunnel_id  = cloudflare_zero_trust_tunnel_cloudflared.cp.id
  config = {
    ingress = concat(local.routes, [{ hostname = null, path = null, service = "http_status:404" }])
  }
}

resource "cloudflare_dns_record" "host" {
  for_each = { for route in local.routes : route.hostname => route }
  zone_id  = var.zone_id
  name     = each.key
  type     = "CNAME"
  content  = "${cloudflare_zero_trust_tunnel_cloudflared.cp.id}.cfargotunnel.com"
  proxied  = true
  ttl      = 1
  comment  = "CloudBridge control plane (through its tunnel, behind Access)"
}

# ---- Access: a machine needs its own token, and a person their allowed e-mail address

resource "cloudflare_zero_trust_access_service_token" "caller" {
  for_each   = local.token_hosts
  account_id = var.account_id
  name       = "cb-${each.key}"
  duration   = "8760h" # rotate yearly: bump client_secret_version
}

resource "cloudflare_zero_trust_access_policy" "caller" {
  for_each   = local.token_hosts
  account_id = var.account_id
  name       = "cb-${each.key}-only"
  decision   = "non_identity"
  include = [{
    service_token = { token_id = cloudflare_zero_trust_access_service_token.caller[each.key].id }
  }]
}

resource "cloudflare_zero_trust_access_application" "machine" {
  for_each                  = local.token_hosts
  account_id                = var.account_id
  name                      = "cb-${each.key}"
  type                      = "self_hosted"
  session_duration          = "15m"
  service_auth_401_redirect = true
  app_launcher_visible      = false
  destinations              = [{ type = "public", uri = each.value }]
  policies = [{
    id         = cloudflare_zero_trust_access_policy.caller[each.key].id
    precedence = 1
  }]
}

resource "cloudflare_zero_trust_access_policy" "people" {
  account_id = var.account_id
  name       = "cb-dashboard-people"
  decision   = "allow"
  include    = [for email in var.dashboard_emails : { email = { email = email } }]
}

resource "cloudflare_zero_trust_access_application" "dashboard" {
  account_id       = var.account_id
  name             = "cb-dashboard"
  type             = "self_hosted"
  session_duration = "24h"
  destinations     = [{ type = "public", uri = "cp.${local.domain}" }]
  policies = [{
    id         = cloudflare_zero_trust_access_policy.people.id
    precedence = 1
  }]
}

# ---- Secrets: in GCP's secret manager for the VM and the cells' Ansible to read; never in an output

resource "google_secret_manager_secret" "stored" {
  for_each  = nonsensitive(toset(keys(local.stored)))
  project   = var.gcp_project_id
  secret_id = each.key
  replication {
    auto {}
  }
  labels = { cb-cell = "control-plane", managed-by = "terraform" }
}

resource "google_secret_manager_secret_version" "stored" {
  for_each    = google_secret_manager_secret.stored
  secret      = each.value.id
  secret_data = local.stored[each.key]
}

resource "google_secret_manager_secret_iam_member" "vm_reads" {
  for_each  = google_secret_manager_secret.stored
  project   = var.gcp_project_id
  secret_id = each.value.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.vm.email}"
}
