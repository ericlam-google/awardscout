"""Secret Manager abstraction with safe local env stub fallback for synthetic mode."""

from __future__ import annotations

import os


def get_secret(secret_name: str, default: str | None = None) -> str | None:
    """Fetch a secret from GCP Secret Manager when enabled, else from environment variables.

    Zero credentials are hardcoded. When running locally in synthetic mode
    (`AWARDSCOUT_USE_SECRET_MANAGER=false`), this reads the corresponding env var
    or returns the provided default (typically None).
    """
    use_sm = os.getenv("AWARDSCOUT_USE_SECRET_MANAGER", "false").lower() == "true"
    project_id = os.getenv("GCP_PROJECT_ID")

    if use_sm and project_id:
        try:
            from google.cloud import secretmanager  # type: ignore[import-not-found]

            client = secretmanager.SecretManagerServiceClient()
            resource = f"projects/{project_id}/secrets/{secret_name}/versions/latest"
            response = client.access_secret_version(request={"name": resource})
            return response.payload.data.decode("utf-8").strip()
        except Exception as exc:
            # Fail safely to environment variable fallback without exposing secret values.
            env_val = os.getenv(secret_name, default)
            if env_val is not None:
                return env_val
            raise RuntimeError(
                f"Secret '{secret_name}' unavailable from Secret Manager ({type(exc).__name__})."
            ) from exc

    return os.getenv(secret_name, default)
