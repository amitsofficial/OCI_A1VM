#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="${1:-.env}"
if ! command -v gh >/dev/null 2>&1; then
  echo "GitHub CLI (gh) is not installed." >&2
  exit 1
fi
if [[ ! -f "$ENV_FILE" ]]; then
  echo "Environment file not found: $ENV_FILE" >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

upload_secret() {
  local name="$1" value="${2:-}"
  if [[ -z "$value" ]]; then return 0; fi
  printf '%s' "$value" | gh secret set "$name"
  printf 'secret %s\n' "$name"
}
upload_file_secret() {
  local name="$1" file="${2:-}"
  if [[ -z "$file" ]]; then return 0; fi
  file="${file/#\~/$HOME}"
  if [[ ! -f "$file" ]]; then
    echo "File for $name not found." >&2
    exit 1
  fi
  gh secret set "$name" < "$file"
  printf 'secret %s\n' "$name"
}
upload_variable() {
  local name="$1" value="${2:-}"
  if [[ -z "$value" ]]; then return 0; fi
  gh variable set "$name" --body "$value"
  printf 'variable %s\n' "$name"
}

upload_secret OCI_USER_OCID "${OCI_USER_OCID:-}"
upload_secret OCI_TENANCY_OCID "${OCI_TENANCY_OCID:-}"
upload_secret OCI_FINGERPRINT "${OCI_FINGERPRINT:-}"
upload_file_secret OCI_PRIVATE_KEY "${OCI_PRIVATE_KEY_FILE:-}"
if [[ -n "${OCI_PRIVATE_KEY:-}" ]]; then upload_secret OCI_PRIVATE_KEY "$OCI_PRIVATE_KEY"; fi
upload_secret OCI_KEY_PASSPHRASE "${OCI_KEY_PASSPHRASE:-}"
upload_file_secret SSH_PUBLIC_KEY "${SSH_PUBLIC_KEY_FILE:-}"
if [[ -n "${SSH_PUBLIC_KEY:-}" ]]; then upload_secret SSH_PUBLIC_KEY "$SSH_PUBLIC_KEY"; fi
for name in OCI_COMPARTMENT_OCID OCI_SUBNET_OCID OCI_IMAGE_OCID OCI_AVAILABILITY_DOMAIN SMTP_USER SMTP_PASS EMAIL_TO; do
  upload_secret "$name" "${!name:-}"
done
for name in OCI_REGION SHAPE SHAPE_CONFIGS BOOT_VOLUME_GB DISPLAY_NAME RUN_MINUTES RETRY_INTERVAL_SECONDS SMTP_HOST SMTP_PORT; do
  upload_variable "$name" "${!name:-}"
done

echo "Done. Review configured entries with: gh secret list and gh variable list"
