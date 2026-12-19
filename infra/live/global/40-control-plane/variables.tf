variable "gcp_project_id" {
  type = string
}

variable "account_id" {
  type = string
}

variable "zone_id" {
  type = string
}

variable "region" {
  type    = string
  default = "asia-south1"
}

variable "machine_type" {
  description = "Measured on the twin: the central stack's memory limits add up to about 1.2 GiB, before Postgres and cloudflared."
  type        = string
  default     = "e2-medium"
}

variable "dashboard_emails" {
  description = "Who may open the dashboard through Access. Empty would make an Access policy that admits nobody."
  type        = list(string)
  validation {
    condition     = length(var.dashboard_emails) > 0
    error_message = "List at least one address: nobody could open the dashboard otherwise."
  }
}
