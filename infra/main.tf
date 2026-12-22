terraform {
  required_version = ">= 1.6.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.40"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

# Secret Manager secret stub (populate value out-of-band; never hardcode in VCS)
resource "google_secret_manager_secret" "gemini_api_key" {
  secret_id = "awardscout-gemini-api-key"
  replication {
    auto {}
  }
}

# Cloud Logging sink stub for structured JSON agent telemetry
resource "google_logging_project_sink" "awardscout_audit" {
  name        = "awardscout-structured-telemetry"
  destination = "logging.googleapis.com/projects/${var.project_id}/locations/global/buckets/_Default"
  filter      = "resource.type=\"cloud_run_revision\" AND jsonPayload.logger=\"awardscout\""
}

# Cloud Run service stub (swap for Vertex AI Agent Engine resource when deploying managed runtime)
resource "google_cloud_run_v2_service" "awardscout" {
  name     = var.service_name
  location = var.region

  template {
    containers {
      image = var.container_image

      env {
        name  = "AWARDSCOUT_USE_SECRET_MANAGER"
        value = "true"
      }
      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name = "GEMINI_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.gemini_api_key.secret_id
            version = "latest"
          }
        }
      }
    }
  }
}
