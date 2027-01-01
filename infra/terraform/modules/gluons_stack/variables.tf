variable "project_id" { type = string }

variable "region" {
  type        = string
  description = "Choose to match the first customer's data residency, not a marketing claim."
}

variable "environment" {
  type = string
  validation {
    condition     = contains(["dev", "staging", "production"], var.environment)
    error_message = "Use a separate project and state for dev, staging or production."
  }
}

variable "deploy_services" {
  type        = bool
  default     = false
  description = "Enable only after approved provisioning, image builds, secret population and migration review."
}

variable "api_image" {
  type    = string
  default = ""
}

variable "web_image" {
  type    = string
  default = ""
}

variable "apple_app_ids" {
  type        = string
  default     = ""
  description = "TEAMID.bundle-id of each Apple app that may open this site's links and use its passkeys, separated by commas."
  validation {
    condition     = can(regex("^(|[A-Z0-9]{10}\\.[A-Za-z0-9.-]+(,[A-Z0-9]{10}\\.[A-Za-z0-9.-]+)*)$", var.apple_app_ids))
    error_message = "Use the ten-character team ID, a dot and the bundle ID, such as ABCDE12345.com.example.gluons."
  }
}

variable "api_url" {
  type        = string
  default     = ""
  description = "Public API origin when there is no api_host. Must be https."
}

variable "web_url" {
  type        = string
  default     = ""
  description = "Public web origin when there is no web_host. Must be https."
}

variable "use_run_app_origins" {
  type        = bool
  default     = false
  description = "Use the deterministic Cloud Run HTTPS origins for the API and web."
}

variable "api_host" {
  type        = string
  default     = ""
  description = "API hostname, such as api.example.com. Needed for the load balancer and uptime checks."
}

variable "web_host" {
  type        = string
  default     = ""
  description = "Web hostname, such as app.example.com."
}

variable "enable_load_balancer" {
  type        = bool
  default     = false
  description = "Create the HTTPS load balancer and Cloud Armor. Needs api_host, web_host and DNS."
}

variable "rate_limit_per_minute" {
  type    = number
  default = 600
}

variable "webhook_rate_limit_per_minute" {
  type    = number
  default = 1200
}

variable "enable_static_egress" {
  type        = bool
  default     = false
  description = "Allocate a static egress NAT IP for outbound webhook/provider allowlisting."
}

variable "enable_business_engine_infra" {
  type        = bool
  default     = false
  description = "Provision business-engine provider secrets, webhook Pub/Sub topics/subscriptions, extra Cloud Tasks queues, KMS media staging bucket, and webhook alerts. Keep false on baseline production pilot until verified in staging."
}

variable "plain_env" {
  type        = map(string)
  default     = {}
  description = "Non-secret settings such as GLUONS_GOOGLE_CLIENT_ID and GLUONS_MAIL_FROM. Secrets never go here."
}

variable "populated_secrets" {
  type        = set(string)
  default     = []
  description = "Optional secrets with a value added, named without the gluons- prefix."
}

variable "database_tier" {
  type    = string
  default = "db-custom-2-7680"
}

variable "database_high_availability" {
  type    = bool
  default = false
}

variable "database_disk_size_gb" {
  type    = number
  default = 20
}

variable "database_disk_autoresize" {
  type    = bool
  default = true
}

variable "database_activation_policy" {
  type    = string
  default = "ALWAYS"
}

variable "backup_retained_count" {
  type    = number
  default = 14
}

variable "log_retention_days" {
  type    = number
  default = 7
}

variable "deletion_protection" {
  type    = bool
  default = true
}

variable "evidence_retention_days" {
  type    = number
  default = 365
}

variable "export_retention_days" {
  type    = number
  default = 30
}

variable "media_staging_retention_days" {
  type    = number
  default = 30
}

variable "max_instances" {
  type    = number
  default = 3
}

variable "min_api_instances" {
  type    = number
  default = 0
}

variable "worker_invoker_iam_check" {
  type        = bool
  default     = true
  description = "Keep Cloud Run's IAM check on the private worker. See the OPEN TEST note in modules/services/main.tf."
}

variable "worker_wake_schedule" {
  type    = string
  default = "* * * * *"
}

variable "worker_wake_enabled" {
  type        = bool
  default     = false
  description = "Enable the periodic worker wake and its silence alert after hosted verification."

  validation {
    condition = !var.worker_wake_enabled || (
      var.deploy_services && var.database_activation_policy == "ALWAYS" &&
      (trimspace(var.alert_email) != "" || length(var.notification_channels) > 0)
    )
    error_message = "Enable worker wake only with deployed services, a running database, and a Cloud Monitoring notification destination."
  }
}

variable "gmail_push_path" {
  type    = string
  default = "/v1/webhooks/gmail"
}

variable "vertex_ai_location" {
  type        = string
  default     = ""
  description = "Where Gemini runs, such as global. Empty uses the deployment's region."
  validation {
    condition     = can(regex("^(|global|[a-z]+-[a-z]+[0-9])$", var.vertex_ai_location))
    error_message = "Use a Google Cloud region such as us-central1, or global."
  }
}

variable "enable_vertex_ai" {
  type        = bool
  default     = false
  description = "Grant Vertex AI use to the worker and evaluator. This is a project-level role."
}

variable "github_repository" {
  type        = string
  default     = ""
  description = "OWNER/REPO for Workload Identity Federation. Empty until a GitHub remote exists."
}

variable "alert_email" {
  type    = string
  default = ""
}

variable "notification_channels" {
  type    = list(string)
  default = []
}

variable "billing_account" {
  type        = string
  default     = ""
  description = "Billing account id for the budget alert."
}

variable "monthly_budget_usd" {
  type    = number
  default = 100
}
