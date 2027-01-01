# Keep raw requests separate from the edge's measurements. Cloud Logging
# accepts labels in a flexible view filter, but not JSON payload fields.
resource "google_logging_log_view" "edge" {
  for_each = {
    mh-edge-measurements = "log_id(\"run.googleapis.com/stdout\") AND labels.mh_measurement=\"edge_request\""
    mh-edge-requests     = "log_id(\"run.googleapis.com/requests\")"
  }
  bucket = local.log_bucket
  name   = each.key
  filter = join(" AND ", [
    "source(\"projects/${var.project}\")",
    "resource.type=\"cloud_run_revision\"",
    "resource.labels.location=\"${var.region}\"",
    "resource.labels.service_name=\"mh-edge\"",
    each.value,
  ])
  depends_on = [google_project_service.this]
}

resource "google_project_iam_member" "vm_edge_view" {
  for_each = google_logging_log_view.edge
  project  = var.project
  role     = "roles/logging.viewAccessor"
  member   = "serviceAccount:${local.vm_sa}"

  condition {
    title      = "read-${each.key}"
    expression = "resource.name == \"${each.value.id}\""
  }
}

# Never use an address as a Terraform resource key: plans are public.
resource "google_monitoring_notification_channel" "health" {
  count        = nonsensitive(length(distinct(var.admins)))
  display_name = "Muxxy System health ${count.index + 1}"
  type         = "email"
  labels       = { email_address = distinct(var.admins)[count.index] }
  depends_on   = [google_project_service.this]
}

# The platform goes first. Give the first release its full six-hour deploy
# limit, rounded up to the next UTC hour. Later deploys never renew this grace.
resource "terraform_data" "first_health_release" {
  input = formatdate("YYYYMMDDhh", timeadd(plantimestamp(), "7h"))
  lifecycle {
    ignore_changes = [input]
  }
}

locals {
  # health/telemetry.py writes the same three series across planner restarts.
  health_gauge = {
    for name in ["pass_age_seconds", "reader_age_seconds", "delivery_ok"] :
    name => "custom_googleapis_com:muxxy_health{monitored_resource=\"global\",project_id=\"${var.project}\",indicator=\"${name}\"}"
  }
  # Give all three series five minutes to appear. Even if no write ever
  # succeeds, alert once the first release was due. PromQL uses UTC.
  health_due       = "(year() * 1e6 + month() * 1e4 + day_of_month() * 100 + hour()) >= ${terraform_data.first_health_release.input}"
  health_reporting = "present_over_time(${local.health_gauge.pass_age_seconds}[8h] offset 5m)"
  health_missing = join(" or ", [
    for gauge in local.health_gauge : "absent_over_time(${gauge}[5m])"
  ])
  health_pass = "last_over_time(${local.health_gauge.pass_age_seconds}[5m])"
  # A new planner may report before its first pass finishes.
  health_started = "present_over_time(${local.health_gauge.pass_age_seconds}[8h] offset 2m)"
  health_alerts = {
    reports = {
      title = "Muxxy stopped reporting System health"
      help  = "Check the planner, its connection to Cloud Monitoring and the server's permission to write metrics."
      # A dead planner makes all three series disappear. Send one alert.
      query = "max(${local.health_missing}) and on() (${local.health_reporting} or on() (${local.health_due}))"
    }
    pass = {
      title = "The System health pass has not finished in two minutes"
      help  = "Check the planner logs for the last successful System health pass and any database errors."
      query = "${local.health_pass} >= 120 or (${local.health_pass} < 0 and on() ${local.health_started})"
    }
    delivery = {
      title = "Muxxy could not confirm event delivery"
      help  = "The planner has not heard from the event service for 30 seconds. Check that the event service runs, then read its log and the planner's log."
      query = "last_over_time(${local.health_gauge.delivery_ok}[5m]) == 0 and on() ${local.health_started}"
    }
  }
}

resource "google_monitoring_alert_policy" "health" {
  for_each              = local.health_alerts
  display_name          = each.value.title
  combiner              = "OR"
  notification_channels = google_monitoring_notification_channel.health[*].name

  documentation {
    content = each.value.help
  }
  conditions {
    display_name = each.value.title
    condition_prometheus_query_language {
      query               = each.value.query
      evaluation_interval = "60s"
      duration            = "0s"
      # The first planner write creates the metric after this stack deploys.
      disable_metric_validation = true
    }
  }
}
