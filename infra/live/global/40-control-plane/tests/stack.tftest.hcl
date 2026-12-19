# Offline: both providers are mocked. A plan, because the VM carries prevent_destroy, which a test apply can't tear down.
mock_provider "cloudflare" {}
mock_provider "google" {}

variables {
  gcp_project_id   = "test-project"
  account_id       = "acct"
  zone_id          = "zone"
  dashboard_emails = ["someone@example.com"]
}

run "no_way_in_but_access" {
  command = plan

  assert {
    condition     = length(google_compute_firewall.iap_ssh.source_ranges) == 1 && contains(google_compute_firewall.iap_ssh.source_ranges, "35.235.240.0/20")
    error_message = "The only inbound rule is IAP's SSH: the VM has no public port."
  }
  assert {
    condition     = one(google_compute_firewall.iap_ssh.allow).ports == tolist(["22"])
    error_message = "Only port 22, and only from IAP."
  }
  assert {
    condition     = length(cloudflare_zero_trust_access_application.machine) == 3 && alltrue([for app in cloudflare_zero_trust_access_application.machine : app.service_auth_401_redirect])
    error_message = "Each machine path has its own Access app, and a blocked machine gets a 401."
  }
  assert {
    condition     = alltrue([for name, record in cloudflare_dns_record.host : record.proxied && record.type == "CNAME"])
    error_message = "Every host goes through the tunnel, proxied."
  }
  assert {
    condition     = length(cloudflare_dns_record.host) == 1 + length(cloudflare_zero_trust_access_application.machine)
    error_message = "A host with no Access app would be public: every host needs one."
  }
  assert {
    condition     = google_compute_instance.cp.labels["cb-ansible-role"] == "control_plane"
    error_message = "Ansible finds the VM by this label."
  }
}

run "the_tunnel_serves_only_what_is_listed" {
  command = plan

  assert {
    condition     = local.routes[0].path == "^/api/v1/write$" && local.routes[1].path == "^/api/v1/query$"
    error_message = "Prometheus publishes the write path to the cells and the query path to the runners, nothing else."
  }
}

run "someone_must_be_able_to_open_the_dashboard" {
  command = plan
  variables {
    dashboard_emails = []
  }
  expect_failures = [var.dashboard_emails]
}
