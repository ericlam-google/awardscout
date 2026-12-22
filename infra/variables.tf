variable "project_id" {
  description = "Public sandbox GCP project ID (do not commit real internal IDs)."
  type        = string
}

variable "region" {
  description = "Default GCP region for Cloud Run and Secret Manager."
  type        = string
  default     = "us-central1"
}

variable "service_name" {
  description = "Cloud Run service name for AwardScout."
  type        = string
  default     = "awardscout-agent"
}

variable "container_image" {
  description = "Container image URI stored in Artifact Registry."
  type        = string
}
