# Secret Manager containers and the KMS key for the credential vault.
#
# This module creates secrets with NO VERSIONS. The owner adds values with
# `gcloud secrets versions add`, so no secret value ever enters Terraform state or git.
# docs/EXTERNAL_DEPENDENCIES.md says what each one is and where it comes from.
terraform {
  required_version = ">= 1.9, < 2.0"
  required_providers {
    google = { source = "hashicorp/google", version = "~> 7.0" }
  }
}

variable "prefix" { type = string }
variable "region" { type = string }
variable "project_number" { type = string }
variable "service_accounts" {
  type        = map(string)
  description = "Service account email by workload name."
}
variable "populated_secrets" {
  type        = set(string)
  default     = []
  description = "Optional secrets the owner has added a value to. Only these are mounted, because Cloud Run refuses a revision that references a secret with no version."
}
variable "enable_business_engine_infra" {
  type        = bool
  default     = false
  description = "Provision Tier 1-3 provider secret slots and dedicated media staging KMS key."
}

locals {
  # name => env var, the workloads allowed to read it, and whether the app cannot start
  # without it. `system-database-url` is absent from the evaluator and billing on purpose:
  # neither has a reason to use the queue and webhook-routing role.
  baseline_catalog = {
    database-url           = { env = "GLUONS_DATABASE_URL", readers = ["api", "mcp", "webhooks", "worker", "evaluator", "billing"], required = true }
    system-database-url    = { env = "GLUONS_SYSTEM_DATABASE_URL", readers = ["api", "mcp", "webhooks", "worker"], required = true }
    signing-key            = { env = "GLUONS_SIGNING_KEY_B64", readers = ["api", "mcp", "webhooks", "worker", "evaluator", "billing"], required = true }
    migration-database-url = { env = "GLUONS_MIGRATION_DATABASE_URL", readers = ["migrator"], required = true }
    app-role-password      = { env = "GLUONS_APP_ROLE_PASSWORD", readers = ["migrator"], required = true }
    system-role-password   = { env = "GLUONS_SYSTEM_ROLE_PASSWORD", readers = ["migrator"], required = true }

    smtp-url                  = { env = "GLUONS_SMTP_URL", readers = ["api", "worker"], required = false }
    apns-private-key          = { env = "GLUONS_APNS_PRIVATE_KEY", readers = ["worker"], required = false }
    google-client-secret      = { env = "GLUONS_GOOGLE_CLIENT_SECRET", readers = ["api", "mcp", "worker"], required = false }
    meta-app-secret           = { env = "GLUONS_META_APP_SECRET", readers = ["api", "webhooks", "worker"], required = false }
    meta-webhook-verify-token = { env = "GLUONS_META_WEBHOOK_VERIFY_TOKEN", readers = ["webhooks"], required = false }
    elevenlabs-api-key        = { env = "GLUONS_ELEVENLABS_API_KEY", readers = ["api", "worker"], required = false }
    elevenlabs-webhook-secret = { env = "GLUONS_ELEVENLABS_WEBHOOK_SECRET", readers = ["webhooks"], required = false }
    elevenlabs-tool-secret    = { env = "GLUONS_ELEVENLABS_TOOL_SECRET", readers = ["api", "webhooks", "worker"], required = false }
    twilio-auth-token         = { env = "GLUONS_TWILIO_AUTH_TOKEN", readers = ["api", "webhooks", "worker"], required = false }
    shopify-client-secret     = { env = "GLUONS_SHOPIFY_CLIENT_SECRET", readers = ["api", "webhooks", "worker"], required = false }
    stripe-secret-key         = { env = "GLUONS_STRIPE_SECRET_KEY", readers = ["api", "worker", "billing"], required = false }
    stripe-webhook-secret     = { env = "GLUONS_STRIPE_WEBHOOK_SECRET", readers = ["webhooks", "billing"], required = false }
    anthropic-api-key         = { env = "GLUONS_ANTHROPIC_API_KEY", readers = ["api", "worker", "evaluator"], required = false }
    openai-api-key            = { env = "GLUONS_OPENAI_API_KEY", readers = ["api", "worker", "evaluator"], required = false }
    private-llm-api-key       = { env = "GLUONS_PRIVATE_LLM_API_KEY", readers = ["api", "worker", "evaluator"], required = false }
  }

  # Business engine Tier 1-3 provider containers (all optional until populated by owner).
  # AWS / Amazon SP-API secrets are intentionally excluded in v1: Amazon marketplace events
  # run in GitHub Actions simulation. Revisit SQS or EventBridge only if live Amazon is enabled later.
  business_engine_catalog = {
    stripe-connect-client-id      = { env = "GLUONS_STRIPE_CONNECT_CLIENT_ID", readers = ["api", "worker"], required = false }
    stripe-connect-oauth-secret   = { env = "GLUONS_STRIPE_CONNECT_OAUTH_SECRET", readers = ["api", "worker", "webhooks"], required = false }
    paddle-api-key                = { env = "GLUONS_PADDLE_API_KEY", readers = ["api", "worker", "billing"], required = false }
    paddle-webhook-secret         = { env = "GLUONS_PADDLE_WEBHOOK_SECRET", readers = ["webhooks", "billing"], required = false }
    lemon-squeezy-api-key         = { env = "GLUONS_LEMON_SQUEEZY_API_KEY", readers = ["api", "worker"], required = false }
    lemon-squeezy-webhook-secret  = { env = "GLUONS_LEMON_SQUEEZY_WEBHOOK_SECRET", readers = ["webhooks"], required = false }
    razorpay-key-id               = { env = "GLUONS_RAZORPAY_KEY_ID", readers = ["api", "worker"], required = false }
    razorpay-key-secret           = { env = "GLUONS_RAZORPAY_KEY_SECRET", readers = ["api", "worker"], required = false }
    razorpay-webhook-secret       = { env = "GLUONS_RAZORPAY_WEBHOOK_SECRET", readers = ["webhooks"], required = false }
    calcom-oauth-client-id        = { env = "GLUONS_CALCOM_OAUTH_CLIENT_ID", readers = ["api", "worker"], required = false }
    calcom-oauth-client-secret    = { env = "GLUONS_CALCOM_OAUTH_CLIENT_SECRET", readers = ["api", "worker"], required = false }
    calcom-webhook-secret         = { env = "GLUONS_CALCOM_WEBHOOK_SECRET", readers = ["webhooks"], required = false }
    klaviyo-oauth-client-id       = { env = "GLUONS_KLAVIYO_OAUTH_CLIENT_ID", readers = ["api", "worker"], required = false }
    klaviyo-oauth-client-secret   = { env = "GLUONS_KLAVIYO_OAUTH_CLIENT_SECRET", readers = ["api", "worker"], required = false }
    klaviyo-webhook-secret        = { env = "GLUONS_KLAVIYO_WEBHOOK_SECRET", readers = ["webhooks"], required = false }
    printful-oauth-client-id      = { env = "GLUONS_PRINTFUL_OAUTH_CLIENT_ID", readers = ["api", "worker"], required = false }
    printful-oauth-client-secret  = { env = "GLUONS_PRINTFUL_OAUTH_CLIENT_SECRET", readers = ["api", "worker"], required = false }
    printful-webhook-secret       = { env = "GLUONS_PRINTFUL_WEBHOOK_SECRET", readers = ["webhooks"], required = false }
    printify-oauth-client-id      = { env = "GLUONS_PRINTIFY_OAUTH_CLIENT_ID", readers = ["api", "worker"], required = false }
    printify-oauth-client-secret  = { env = "GLUONS_PRINTIFY_OAUTH_CLIENT_SECRET", readers = ["api", "worker"], required = false }
    printify-webhook-secret       = { env = "GLUONS_PRINTIFY_WEBHOOK_SECRET", readers = ["webhooks"], required = false }
    cjdropshipping-api-key        = { env = "GLUONS_CJDROPSHIPPING_API_KEY", readers = ["api", "worker"], required = false }
    cjdropshipping-webhook-secret = { env = "GLUONS_CJDROPSHIPPING_WEBHOOK_SECRET", readers = ["webhooks"], required = false }
    loop-returns-api-key          = { env = "GLUONS_LOOP_RETURNS_API_KEY", readers = ["api", "worker"], required = false }
    loop-returns-oauth-secret     = { env = "GLUONS_LOOP_RETURNS_OAUTH_SECRET", readers = ["api", "worker"], required = false }
    loop-returns-webhook-secret   = { env = "GLUONS_LOOP_RETURNS_WEBHOOK_SECRET", readers = ["webhooks"], required = false }
    shiprocket-webhook-secret     = { env = "GLUONS_SHIPROCKET_WEBHOOK_SECRET", readers = ["webhooks"], required = false }
    shippo-oauth-client-id        = { env = "GLUONS_SHIPPO_OAUTH_CLIENT_ID", readers = ["api", "worker"], required = false }
    shippo-oauth-client-secret    = { env = "GLUONS_SHIPPO_OAUTH_CLIENT_SECRET", readers = ["api", "worker"], required = false }
    shippo-webhook-secret         = { env = "GLUONS_SHIPPO_WEBHOOK_SECRET", readers = ["webhooks"], required = false }
    teachable-oauth-client-id     = { env = "GLUONS_TEACHABLE_OAUTH_CLIENT_ID", readers = ["api", "worker"], required = false }
    teachable-oauth-client-secret = { env = "GLUONS_TEACHABLE_OAUTH_CLIENT_SECRET", readers = ["api", "worker"], required = false }
    teachable-webhook-secret      = { env = "GLUONS_TEACHABLE_WEBHOOK_SECRET", readers = ["webhooks"], required = false }
    circle-admin-api-token        = { env = "GLUONS_CIRCLE_ADMIN_API_TOKEN", readers = ["api", "worker"], required = false }
    circle-webhook-secret         = { env = "GLUONS_CIRCLE_WEBHOOK_SECRET", readers = ["webhooks"], required = false }
    skool-bridge-webhook-secret   = { env = "GLUONS_SKOOL_BRIDGE_WEBHOOK_SECRET", readers = ["webhooks"], required = false }
    beehiiv-oauth-client-id       = { env = "GLUONS_BEEHIIV_OAUTH_CLIENT_ID", readers = ["api", "worker"], required = false }
    beehiiv-oauth-client-secret   = { env = "GLUONS_BEEHIIV_OAUTH_CLIENT_SECRET", readers = ["api", "worker"], required = false }
    beehiiv-svix-secret           = { env = "GLUONS_BEEHIIV_SVIX_SECRET", readers = ["webhooks"], required = false }
    etsy-keystring                = { env = "GLUONS_ETSY_KEYSTRING", readers = ["api", "worker"], required = false }
    etsy-shared-secret            = { env = "GLUONS_ETSY_SHARED_SECRET", readers = ["api", "worker"], required = false }
    etsy-webhook-secret           = { env = "GLUONS_ETSY_WEBHOOK_SECRET", readers = ["webhooks"], required = false }
    tiktok-shop-app-key           = { env = "GLUONS_TIKTOK_SHOP_APP_KEY", readers = ["api", "worker"], required = false }
    tiktok-shop-app-secret        = { env = "GLUONS_TIKTOK_SHOP_APP_SECRET", readers = ["api", "worker", "webhooks"], required = false }
  }

  catalog = var.enable_business_engine_infra ? merge(local.baseline_catalog, local.business_engine_catalog) : local.baseline_catalog

  grants = merge([
    for name, secret in local.catalog : {
      for reader in secret.readers : "${name}:${reader}" => { secret = name, reader = reader }
    }
  ]...)

  workloads = toset(flatten([for secret in values(local.catalog) : secret.readers]))

  # Which secrets each workload receives as environment variables.
  mounted_env = {
    for workload in local.workloads : workload => {
      for name, secret in local.catalog : secret.env => "gluons-${name}"
      if contains(secret.readers, workload) && (secret.required || contains(var.populated_secrets, name))
    }
  }
}

resource "google_secret_manager_secret" "secret" {
  for_each  = local.catalog
  secret_id = "gluons-${each.key}"

  labels = {
    required = tostring(each.value.required)
  }

  replication {
    user_managed {
      replicas {
        location = var.region
      }
    }
  }
}

resource "google_secret_manager_secret_iam_member" "reader" {
  for_each  = local.grants
  secret_id = google_secret_manager_secret.secret[each.value.secret].id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${var.service_accounts[each.value.reader]}"
}

resource "google_kms_key_ring" "vault" {
  name     = "${var.prefix}-vault"
  location = var.region
}

resource "google_kms_crypto_key" "vault" {
  name            = "provider-credentials"
  key_ring        = google_kms_key_ring.vault.id
  rotation_period = "7776000s"

  lifecycle {
    prevent_destroy = true
  }
}

# The webhooks service only routes events and the worker does the credentialed work, so it
# has no key access. The MCP service needs it because connect_service seals a PKCE verifier.
resource "google_kms_crypto_key_iam_member" "vault_user" {
  for_each      = toset(["api", "mcp", "worker"])
  crypto_key_id = google_kms_crypto_key.vault.id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "serviceAccount:${var.service_accounts[each.value]}"
}

# Dedicated KMS key for temporary media staging objects so Cloud Storage never holds IAM grants
# on the provider credential vault key.
resource "google_kms_crypto_key" "media_staging" {
  count           = var.enable_business_engine_infra ? 1 : 0
  name            = "media-staging"
  key_ring        = google_kms_key_ring.vault.id
  rotation_period = "7776000s"

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_kms_crypto_key_iam_member" "media_staging_gcs" {
  count         = var.enable_business_engine_infra ? 1 : 0
  crypto_key_id = google_kms_crypto_key.media_staging[0].id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "serviceAccount:service-${var.project_number}@gs-project-accounts.iam.gserviceaccount.com"
}

output "kms_key_id" { value = google_kms_crypto_key.vault.id }
output "media_kms_key_id" { value = var.enable_business_engine_infra ? google_kms_crypto_key.media_staging[0].id : null }
output "media_kms_key_name" { value = var.enable_business_engine_infra ? google_kms_crypto_key.media_staging[0].name : null }
output "mounted_env" {
  description = "Env var to secret id, by workload."
  value       = local.mounted_env
}
output "secret_ids" {
  description = "Every secret container, all of which start empty."
  value       = [for secret in google_secret_manager_secret.secret : secret.secret_id]
}
