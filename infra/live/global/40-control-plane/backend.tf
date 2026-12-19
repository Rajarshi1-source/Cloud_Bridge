terraform {
  backend "gcs" {
    bucket = "cb-tfstate-gcp"
    prefix = "global/control-plane"
  }
}
