# Plan only, against local mocks. No Google account, state bucket or secrets.
mock_provider "google" {
  mock_data "google_project" {
    defaults = { number = "123456789012" }
  }
  mock_resource "google_monitoring_notification_channel" {
    override_during = plan
    defaults        = { name = "projects/health-test/notificationChannels/123" }
  }
}
mock_provider "google-beta" {}
mock_provider "random" {}

# The platform imports this container. Mock providers cannot perform imports.
override_resource {
  target = google_secret_manager_secret.this["TYPESAFE_API_KEY"]
}

variables {
  project          = "health-test"
  project_number   = "123456789012"
  region           = "us-central1"
  zone             = "us-central1-a"
  state_bucket     = "health-test-state"
  console_site     = "health-test"
  github_repo      = "example/health-test"
  google_client_id = "example"
  operators        = ["operator@example.test", "admin@example.test"]
  admins           = ["admin@example.test"]
}

run "only_named_sysadmins_get_email" {
  command = plan
  assert {
    condition = (
      length(google_monitoring_notification_channel.health) == 1 &&
      google_monitoring_notification_channel.health[0].labels.email_address == "admin@example.test" &&
      issensitive(google_monitoring_notification_channel.health[0].labels.email_address)
    )
    error_message = "Use only the named sysadmins and keep their addresses out of plans."
  }
  assert {
    condition = (
      length(google_monitoring_alert_policy.health) == 3 &&
      alltrue([for alert in google_monitoring_alert_policy.health :
        one(alert.notification_channels) == "projects/health-test/notificationChannels/123"
      ]) &&
      alltrue([for gauge in local.health_gauge :
        strcontains(local.health_alerts.reports.query, "absent_over_time(${gauge}[5m])")
      ]) &&
      strcontains(local.health_alerts.reports.query, local.health_due) &&
      strcontains(local.health_alerts.reports.query, local.health_reporting) &&
      strcontains(local.health_alerts.pass.query, ">= 120") &&
      strcontains(local.health_alerts.delivery.query, "== 0")
    )
    error_message = "Watch for a missing report, a stalled pass and failed event delivery."
  }
}

run "no_implicit_recipients" {
  command = plan
  variables {
    admins = []
  }
  expect_failures = [var.admins]
}

run "no_unknown_account" {
  command = plan
  variables {
    admins = ["unknown@example.test"]
  }
  expect_failures = [var.admins]
}
