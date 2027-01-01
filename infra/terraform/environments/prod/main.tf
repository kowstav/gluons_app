# Gluons production environment. NOTHING HERE HAS BEEN APPLIED OR PLANNED AGAINST A REAL PROJECT.
# `terraform apply` creates chargeable resources and needs the owner's explicit approval.
# Production stays blocked until staging passes every acceptance test in
# docs/DEPLOYMENT_STATUS.md.
#
# ESTIMATED COST, UNVERIFIED. Written from memory of list prices, not checked against the
# Google Cloud pricing pages or a billing export, and excludes egress and provider usage.
# Use the Pricing Calculator before approving. Rough USD per month, us-central1:
#   Cloud SQL db-custom-2-7680, regional HA, 50 GB       230 to 300
#   Cloud Run, one warm API instance plus traffic        40 to 120
#   Load balancer forwarding rules                       18 to 30
#   Cloud Armor policy and rules                          8 to 15
#   KMS, Secret Manager, Artifact Registry, Pub/Sub       5 to 20
#   Cloud Scheduler, Cloud Tasks, Logging, Monitoring     5 to 30
#   Total                                                 about 305 to 515
terraform {
  required_version = ">= 1.9, < 2.0"
  required_providers {
    google = { source = "hashicorp/google", version = "~> 7.0" }
  }
  backend "gcs" {
    # Supply the bucket at init: terraform init -backend-config="bucket=YOUR_STATE_BUCKET"
    prefix = "gluons/prod"
  }
}

variable "project_id" { type = string }
variable "region" {
  type    = string
  default = "us-central1"
}
variable "deploy_services" {
  type    = bool
  default = false
}
variable "api_image" {
  type    = string
  default = ""
}
variable "apple_app_ids" {
  type    = string
  default = ""
}
variable "web_image" {
  type    = string
  default = ""
}
variable "api_host" {
  type    = string
  default = ""
}
variable "web_host" {
  type    = string
  default = ""
}
variable "enable_load_balancer" {
  type    = bool
  default = false
}
variable "enable_static_egress" {
  type    = bool
  default = false
}
variable "enable_business_engine_infra" {
  type    = bool
  default = false
}
variable "private_pilot" {
  type        = bool
  default     = false
  description = "Use the small, explicitly scheduled production pilot profile with Cloud Run HTTPS origins."

  validation {
    condition = !var.private_pilot || (
      !var.enable_load_balancer && !var.enable_static_egress && var.api_host == "" && var.web_host == "" &&
      var.billing_account == "" && var.worker_invoker_iam_check &&
      (var.pilot_database_running || !var.worker_wake_enabled)
    )
    error_message = "The private pilot keeps load balancer, Cloud Armor and static NAT out, and uses Cloud Run origins, owner-managed billing alerts, and IAM on the worker. Turn off the schedule before stopping the database."
  }
}
variable "pilot_database_running" {
  type        = bool
  default     = false
  description = "Start the private production pilot database during the approved test window."
}
variable "plain_env" {
  type    = map(string)
  default = {}
}
variable "populated_secrets" {
  type    = set(string)
  default = []
}
variable "github_repository" {
  type    = string
  default = ""
}
variable "alert_email" {
  type    = string
  default = ""
}
variable "notification_channels" {
  type    = list(string)
  default = []
}
variable "worker_wake_enabled" {
  type    = bool
  default = false
}
variable "billing_account" {
  type    = string
  default = ""
}
variable "worker_invoker_iam_check" {
  type    = bool
  default = true
}

provider "google" {
  project = var.project_id
  region  = var.region
}

locals {
  deployment_profile = {
    database_tier              = var.private_pilot ? "db-f1-micro" : "db-custom-2-7680"
    database_high_availability = !var.private_pilot
    database_disk_size_gb      = var.private_pilot ? 10 : 50
    database_disk_autoresize   = !var.private_pilot
    database_activation        = var.private_pilot && !var.pilot_database_running ? "NEVER" : "ALWAYS"
    backup_retained_count      = var.private_pilot ? 7 : 30
    log_retention_days         = var.private_pilot ? 2 : 7
    max_instances              = var.private_pilot ? 1 : 10
    min_api_instances          = var.private_pilot ? 0 : 1
    use_run_app_origins        = var.private_pilot
  }
}

module "gluons" {
  source = "../../modules/gluons_stack"

  environment = "production"
  project_id  = var.project_id
  region      = var.region

  deploy_services   = var.deploy_services
  api_image         = var.api_image
  web_image         = var.web_image
  apple_app_ids     = var.apple_app_ids
  api_host          = var.api_host
  web_host          = var.web_host
  plain_env         = var.plain_env
  populated_secrets = var.populated_secrets

  database_tier                = local.deployment_profile.database_tier
  database_high_availability   = local.deployment_profile.database_high_availability
  database_disk_size_gb        = local.deployment_profile.database_disk_size_gb
  database_disk_autoresize     = local.deployment_profile.database_disk_autoresize
  database_activation_policy   = local.deployment_profile.database_activation
  backup_retained_count        = local.deployment_profile.backup_retained_count
  log_retention_days           = local.deployment_profile.log_retention_days
  deletion_protection          = true
  evidence_retention_days      = 365
  export_retention_days        = 30
  max_instances                = local.deployment_profile.max_instances
  min_api_instances            = local.deployment_profile.min_api_instances
  use_run_app_origins          = local.deployment_profile.use_run_app_origins
  enable_load_balancer         = var.enable_load_balancer
  enable_static_egress         = var.enable_static_egress
  enable_business_engine_infra = var.enable_business_engine_infra
  worker_invoker_iam_check     = var.worker_invoker_iam_check

  github_repository     = var.github_repository
  alert_email           = var.alert_email
  notification_channels = var.notification_channels
  worker_wake_enabled   = var.worker_wake_enabled
  billing_account       = var.billing_account
  monthly_budget_usd    = 500
}

output "gluons" { value = module.gluons }
output "deployment_profile" { value = local.deployment_profile }
