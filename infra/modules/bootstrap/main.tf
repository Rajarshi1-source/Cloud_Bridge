# Argo CD and the root ApplicationSet on a managed cell: the only things Terraform puts in a cluster.
# The same chart version and ApplicationSet template as the budget cells' Ansible role.
variable "cell" {
  type = string
}

variable "ring" {
  type = string
  validation {
    condition     = contains(["ring-canary", "ring-main"], var.ring)
    error_message = "ring must be ring-canary or ring-main."
  }
}

variable "dispatch_token" {
  description = "GitHub token Argo CD reports finished syncs with. Empty leaves notifications off: an ephemeral cell has no parity run to trigger."
  type        = string
  default     = ""
  sensitive   = true
}

variable "argocd_chart_version" {
  type    = string
  default = "10.10.5" # = argocd_autodeploy_chart_version (Argo CD v3.5.5)
}

locals {
  appset = templatefile("${path.module}/../../../gitops/bootstrap/applicationset.yaml.tftpl", {
    cell = var.cell
    ring = var.ring
  })
  notifications = yamldecode(templatefile("${path.module}/../../../gitops/bootstrap/argocd-notifications.yaml.tftpl", {
    cell         = var.cell
    ring         = var.ring
    dispatch_url = "https://api.github.com"
    repo         = "Rajarshi1-source/Cloud_Bridge"
  }))
  notify = nonsensitive(var.dispatch_token != "")
}

resource "helm_release" "argocd" {
  name             = "argocd"
  namespace        = "argocd"
  create_namespace = true
  repository       = "https://argoproj.github.io/argo-helm"
  chart            = "argo-cd"
  version          = var.argocd_chart_version
  wait             = true
  values = concat([yamlencode({
    dex           = { enabled = false }
    notifications = { enabled = false }
    configs       = { params = { "server.insecure" = true } }
    server        = { service = { type = "ClusterIP" } } # reached by port-forward, never exposed
  })], local.notify ? [yamlencode({ notifications = merge(local.notifications, { secret = { create = true } }) })] : [])
  set_sensitive = [for token in(local.notify ? [var.dispatch_token] : []) : { name = "notifications.secret.items.dispatch-token", value = token }]
}

# A local chart rather than kubernetes_manifest: that resource needs the ApplicationSet CRD to exist
# at plan time, which it can't on a new cluster.
resource "helm_release" "root_appset" {
  name       = "cloudbridge-root"
  namespace  = "argocd"
  chart      = "${path.module}/chart"
  values     = [yamlencode({ manifest = local.appset })]
  depends_on = [helm_release.argocd]
}

output "argocd_chart_version" {
  value = var.argocd_chart_version
}

output "root_appset" {
  value = local.appset
}
