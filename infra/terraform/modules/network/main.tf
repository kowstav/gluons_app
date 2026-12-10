# Private network for Cloud SQL. Cloud Run reaches the database through Direct VPC egress,
# so no service account needs a Cloud SQL role and the instance has no public address.
terraform {
  required_version = ">= 1.9, < 2.0"
  required_providers {
    google = { source = "hashicorp/google", version = "~> 7.0" }
  }
}

variable "prefix" { type = string }
variable "region" { type = string }
variable "runtime_cidr" {
  type    = string
  default = "10.20.0.0/24"
}
variable "enable_static_egress" {
  type        = bool
  default     = false
  description = "Allocate a static Cloud NAT egress IP when external payment or webhook providers require IP allowlists."
}

resource "google_compute_network" "private" {
  name                    = var.prefix
  auto_create_subnetworks = false
}

resource "google_compute_subnetwork" "runtime" {
  name                     = "${var.prefix}-runtime"
  region                   = var.region
  ip_cidr_range            = var.runtime_cidr
  network                  = google_compute_network.private.id
  private_ip_google_access = true
}

resource "google_compute_global_address" "sql" {
  name          = "${var.prefix}-sql"
  purpose       = "VPC_PEERING"
  address_type  = "INTERNAL"
  prefix_length = 16
  network       = google_compute_network.private.id
}

resource "google_service_networking_connection" "sql" {
  network                 = google_compute_network.private.id
  service                 = "servicenetworking.googleapis.com"
  reserved_peering_ranges = [google_compute_global_address.sql.name]
}

resource "google_compute_address" "egress" {
  count  = var.enable_static_egress ? 1 : 0
  name   = "${var.prefix}-egress"
  region = var.region
}

resource "google_compute_router" "egress" {
  count   = var.enable_static_egress ? 1 : 0
  name    = "${var.prefix}-egress"
  region  = var.region
  network = google_compute_network.private.id
}

resource "google_compute_router_nat" "egress" {
  count                              = var.enable_static_egress ? 1 : 0
  name                               = "${var.prefix}-egress"
  router                             = google_compute_router.egress[0].name
  region                             = var.region
  nat_ip_allocate_option             = "MANUAL_ONLY"
  nat_ips                            = [google_compute_address.egress[0].self_link]
  source_subnetwork_ip_ranges_to_nat = "LIST_OF_SUBNETWORKS"

  subnetwork {
    name                    = google_compute_subnetwork.runtime.id
    source_ip_ranges_to_nat = ["ALL_IP_RANGES"]
  }
}

output "network_id" { value = google_compute_network.private.id }
output "network_name" { value = google_compute_network.private.name }
output "subnetwork_name" { value = google_compute_subnetwork.runtime.name }
output "egress_static_ip" { value = var.enable_static_egress ? google_compute_address.egress[0].address : null }
output "egress_static_ip_name" { value = var.enable_static_egress ? google_compute_address.egress[0].name : null }
