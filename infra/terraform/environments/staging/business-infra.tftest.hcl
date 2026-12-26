mock_provider "google" {
  mock_data "google_project" {
    defaults = {
      number = "123456789012"
    }
  }
}

variables {
  project_id = "gluons-fictional-staging-test"
}

run "default_profile_adds_zero_business_engine_delta" {
  command = plan

  assert {
    condition     = !contains(output.gluons.secret_ids, "gluons-paddle-api-key") && length(output.gluons.webhook_subscription_names) == 0 && output.gluons.media_staging_bucket == null && !contains(keys(output.gluons.queue_ids), "marketplace-sync")
    error_message = "With enable_business_engine_infra=false (default), baseline plans must carry zero business-engine infrastructure delta."
  }
}

run "business_infra_staging_baseline" {
  command = plan

  variables {
    enable_business_engine_infra = true
  }

  assert {
    condition     = contains(output.gluons.secret_ids, "gluons-stripe-connect-oauth-secret") && contains(output.gluons.secret_ids, "gluons-paddle-api-key") && contains(output.gluons.secret_ids, "gluons-lemon-squeezy-api-key") && contains(output.gluons.secret_ids, "gluons-razorpay-key-secret") && contains(output.gluons.secret_ids, "gluons-calcom-oauth-client-secret") && contains(output.gluons.secret_ids, "gluons-klaviyo-oauth-client-secret") && contains(output.gluons.secret_ids, "gluons-printful-oauth-client-secret") && contains(output.gluons.secret_ids, "gluons-printify-oauth-client-secret") && contains(output.gluons.secret_ids, "gluons-cjdropshipping-api-key") && contains(output.gluons.secret_ids, "gluons-loop-returns-api-key") && contains(output.gluons.secret_ids, "gluons-shiprocket-webhook-secret") && contains(output.gluons.secret_ids, "gluons-shippo-oauth-client-secret") && contains(output.gluons.secret_ids, "gluons-teachable-oauth-client-secret") && contains(output.gluons.secret_ids, "gluons-circle-admin-api-token") && contains(output.gluons.secret_ids, "gluons-beehiiv-oauth-client-secret") && contains(output.gluons.secret_ids, "gluons-etsy-keystring") && contains(output.gluons.secret_ids, "gluons-tiktok-shop-app-secret")
    error_message = "Expected Tier 1-3 non-AWS provider secret containers must exist in Secret Manager."
  }

  assert {
    condition     = !contains(output.gluons.secret_ids, "gluons-amazon-sp-lwa-client-id") && !contains(output.gluons.secret_ids, "gluons-amazon-sp-lwa-client-secret") && !contains(output.gluons.secret_ids, "gluons-amazon-eventbridge-shared-secret")
    error_message = "Release 1 keeps AWS/Amazon secrets excluded while Amazon marketplace events simulate on GitHub."
  }

  assert {
    condition     = contains(keys(output.gluons.queue_ids), "marketplace-sync") && contains(keys(output.gluons.queue_ids), "creator-campaign-sync") && contains(keys(output.gluons.queue_ids), "logistics-labels")
    error_message = "Rate-limited Cloud Tasks queues for marketplaces, creator campaigns, and logistics must exist."
  }

  assert {
    condition     = contains(keys(output.gluons.topic_ids), "webhooks-payments") && contains(keys(output.gluons.topic_ids), "webhooks-commerce") && contains(keys(output.gluons.topic_ids), "webhooks-creator") && contains(keys(output.gluons.topic_ids), "webhooks-logistics") && contains(keys(output.gluons.topic_ids), "webhooks-marketplaces")
    error_message = "Webhook Pub/Sub fan-out topics must exist."
  }

  assert {
    condition     = output.gluons.webhook_subscription_names["webhooks-payments"] == "gluons-staging-webhooks-payments-worker" && output.gluons.webhook_subscription_names["webhooks-commerce"] == "gluons-staging-webhooks-commerce-worker" && output.gluons.webhook_subscription_names["webhooks-creator"] == "gluons-staging-webhooks-creator-worker" && output.gluons.webhook_subscription_names["webhooks-logistics"] == "gluons-staging-webhooks-logistics-worker" && output.gluons.webhook_subscription_names["webhooks-marketplaces"] == "gluons-staging-webhooks-marketplaces-worker" && output.gluons.webhook_dead_letter_max_attempts == 5
    error_message = "Every webhook topic must have a worker consumer subscription wired to the dead-letters topic after 5 attempts."
  }

  assert {
    condition     = output.gluons.media_staging_bucket == "gluons-fictional-staging-test-gluons-staging-media-staging" && output.gluons.media_kms_key_name == "media-staging" && output.gluons.media_staging_encrypted
    error_message = "Staging media bucket must be provisioned with dedicated KMS encryption."
  }

  assert {
    condition     = output.gluons.egress_static_ip_name == null
    error_message = "Static NAT egress must remain disabled unless explicitly enabled."
  }

  assert {
    condition     = !contains(keys(output.gluons.mounted_secret_env["api"]), "GLUONS_PADDLE_API_KEY") && !contains(keys(output.gluons.mounted_secret_env["webhooks"]), "GLUONS_PADDLE_WEBHOOK_SECRET")
    error_message = "Unpopulated optional secrets must stay unmounted so Cloud Run revisions do not reference empty secrets."
  }
}

run "populated_secrets_mount_to_least_privilege_workloads" {
  command = plan

  variables {
    enable_business_engine_infra = true
    populated_secrets            = ["paddle-api-key", "paddle-webhook-secret", "etsy-webhook-secret"]
  }

  assert {
    condition     = output.gluons.mounted_secret_env["api"]["GLUONS_PADDLE_API_KEY"] == "gluons-paddle-api-key" && output.gluons.mounted_secret_env["billing"]["GLUONS_PADDLE_API_KEY"] == "gluons-paddle-api-key" && !contains(keys(output.gluons.mounted_secret_env["webhooks"]), "GLUONS_PADDLE_API_KEY")
    error_message = "Paddle API key must mount only on api, worker, and billing."
  }

  assert {
    condition     = output.gluons.mounted_secret_env["webhooks"]["GLUONS_ETSY_WEBHOOK_SECRET"] == "gluons-etsy-webhook-secret" && !contains(keys(output.gluons.mounted_secret_env["api"]), "GLUONS_ETSY_WEBHOOK_SECRET")
    error_message = "Etsy webhook secret must mount only on webhooks."
  }
}

run "static_egress_opt_in" {
  command = plan

  variables {
    enable_static_egress = true
  }

  assert {
    condition     = output.gluons.egress_static_ip_name == "gluons-staging-egress"
    error_message = "Enabling static egress must allocate a Cloud NAT static IP."
  }
}

run "credit_limited_pilot_rejects_static_egress" {
  command = plan

  variables {
    credit_limited_pilot = true
    enable_static_egress = true
  }

  expect_failures = [var.credit_limited_pilot]
}

run "credit_limited_pilot_rejects_load_balancer" {
  command = plan

  variables {
    credit_limited_pilot = true
    enable_load_balancer = true
  }

  expect_failures = [var.credit_limited_pilot]
}

run "vertex_ai_is_off_by_default" {
  command = plan

  assert {
    condition     = !contains(keys(output.gluons.runtime_env), "GLUONS_GOOGLE_GENAI_PROJECT") && !contains(keys(output.gluons.runtime_env), "GLUONS_GOOGLE_GENAI_LOCATION")
    error_message = "Gemini stays off until enable_vertex_ai is set."
  }
}

run "vertex_ai_on_gives_the_workloads_a_project_and_location" {
  command = plan

  variables {
    enable_vertex_ai   = true
    vertex_ai_location = "global"
  }

  assert {
    condition     = output.gluons.runtime_env["GLUONS_GOOGLE_GENAI_PROJECT"] == "gluons-fictional-staging-test" && output.gluons.runtime_env["GLUONS_GOOGLE_GENAI_LOCATION"] == "global"
    error_message = "With enable_vertex_ai, the workloads get the project and location for Gemini."
  }
}
