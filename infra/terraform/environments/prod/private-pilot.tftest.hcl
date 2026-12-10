mock_provider "google" {
  mock_data "google_project" {
    defaults = {
      number = "123456789012"
    }
  }
}

variables {
  project_id = "gluons-fictional-budget-test"
}

run "normal_profile_defaults" {
  command = plan

  assert {
    condition     = output.deployment_profile.database_high_availability && output.deployment_profile.min_api_instances == 1 && output.deployment_profile.database_activation == "ALWAYS"
    error_message = "The normal production profile must keep its standard availability."
  }
}

run "private_pilot_starts_paused" {
  command = plan

  variables {
    private_pilot = true
  }

  assert {
    condition = (
      output.deployment_profile.database_tier == "db-f1-micro" &&
      !output.deployment_profile.database_high_availability &&
      output.deployment_profile.database_disk_size_gb == 10 &&
      !output.deployment_profile.database_disk_autoresize &&
      output.deployment_profile.database_activation == "NEVER" &&
      output.deployment_profile.backup_retained_count == 7 &&
      output.deployment_profile.log_retention_days == 2 &&
      output.deployment_profile.min_api_instances == 0 &&
      output.deployment_profile.max_instances == 1 &&
      output.deployment_profile.use_run_app_origins &&
      output.gluons.media_staging_bucket == null &&
      length(output.gluons.webhook_subscription_names) == 0 &&
      !contains(output.gluons.secret_ids, "gluons-paddle-api-key")
    )
    error_message = "The private profile must start with a paused small database, retained backups, scale-to-zero services, and zero business-engine infrastructure delta."
  }
}

run "approved_database_window" {
  command = plan

  variables {
    private_pilot          = true
    pilot_database_running = true
  }

  assert {
    condition     = output.deployment_profile.database_activation == "ALWAYS"
    error_message = "An explicitly opened pilot window must start the database."
  }
}

run "stopped_database_rejects_worker_schedule" {
  command = plan

  variables {
    private_pilot       = true
    worker_wake_enabled = true
  }

  expect_failures = [var.private_pilot]
}

run "private_pilot_rejects_static_egress" {
  command = plan

  variables {
    private_pilot        = true
    enable_static_egress = true
  }

  expect_failures = [var.private_pilot]
}
