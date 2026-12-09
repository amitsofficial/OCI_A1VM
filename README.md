# OCI_A1VM

OCI_A1VM is a GitHub Actions project that repeatedly attempts to create an Oracle Cloud Always Free ARM instance (`VM.Standard.A1.Flex`) using the official OCI Python SDK. Popular regions often return **“Out of host capacity”**; this project retries automatically.

> **Security:** Repository Actions logs can be public. This project redacts credentials and account identifiers from log output. Keep repository secrets private and review permissions before using a public repository.

## Features

- Scheduled retries every 12 minutes (UTC), with a bounded retry loop per run.
- Tries configured Flex sizes in order, by availability domain.
- Selects a public subnet and a suitable Canonical Ubuntu 24.04 image automatically, or accepts explicit OCIDs.
- Checks for an existing instance before creating another.
- Disables its own workflow after detecting or creating the requested instance.
- Sends the instance public IP, OCID and SSH command by email when SMTP is configured.
- Check-only and test-email modes.
- Redacts secrets, OCIDs, IP addresses, email addresses, fingerprints, URLs and request IDs from logs.

## Project structure

```text
.github/workflows/OCI_A1VM.yml
docs/TROUBLESHOOTING.md
scripts/set_github_secrets.sh
tests/test_sniper.py
.env.example
.gitignore
oracle_sniper.py
requirements.txt
requirements-dev.txt
README.md
```

## Quick start

1. Create an OCI API signing key and an SSH key pair.
2. Add the required OCI and SSH values as GitHub repository secrets.
3. Optionally configure SMTP secrets for email notifications.
4. Review the workflow variables and choose your region and retry sizes.
5. Enable GitHub Actions and enable the `OCI_A1VM` workflow.
6. Run the workflow manually in **check** mode and review the result.
7. If check mode succeeds, run **run** mode or let the schedule retry automatically.

## Create an OCI API key

1. Sign in to Oracle Cloud Console.
2. Open **Profile → My profile → API keys** (menu wording may vary).
3. Select **Add API key** and generate a key pair, or upload your existing public key.
4. Securely keep the private key and copy the fingerprint shown by OCI.
5. Copy your user OCID and tenancy OCID.
6. Ensure the user has OCI IAM policy permissions to manage compute instances and use the selected network resources in the target compartment.

## Create an SSH key pair

Run locally:

```bash
ssh-keygen -t ed25519 -f oci_ssh
```

Use the contents of `oci_ssh.pub` as `SSH_PUBLIC_KEY`. Keep `oci_ssh` private. Never publish the SSH private key.

## GitHub repository secrets

Open **Settings → Secrets and variables → Actions → New repository secret**.

| Secret | Required | Value |
|---|---:|---|
| `OCI_USER_OCID` | Yes | OCI user OCID |
| `OCI_TENANCY_OCID` | Yes | OCI tenancy OCID |
| `OCI_FINGERPRINT` | Yes | OCI API key fingerprint |
| `OCI_PRIVATE_KEY` | Yes | Full PEM private key contents |
| `SSH_PUBLIC_KEY` | Yes | One-line SSH public key |
| `OCI_KEY_PASSPHRASE` | No | API key passphrase, if encrypted |
| `OCI_COMPARTMENT_OCID` | No | Target compartment; defaults to tenancy |
| `OCI_SUBNET_OCID` | No | Pin a specific public subnet |
| `OCI_IMAGE_OCID` | No | Pin a compatible image |
| `OCI_AVAILABILITY_DOMAIN` | No | Restrict attempts to one AD |
| `SMTP_USER` | No | Sender email address |
| `SMTP_PASS` | No | SMTP password or provider app password |
| `EMAIL_TO` | No | Recipient; defaults to SMTP_USER |

The GitHub workflow expects key contents in secrets. File-based key inputs are supported for local use only.

## GitHub Actions variables

Open **Settings → Secrets and variables → Actions → Variables**. These are optional; defaults are shown.

| Variable | Default | Description |
|---|---|---|
| `OCI_REGION` | `ap-mumbai-1` | OCI region identifier |
| `SHAPE` | `VM.Standard.A1.Flex` | Only permitted shape; paid shapes are rejected |
| `SHAPE_CONFIGS` | `2:12,1:6` | Flex sizes in OCPU:RAM GB format |
| `BOOT_VOLUME_GB` | `100` | Boot volume size |
| `DISPLAY_NAME` | `free-arm-server` | Instance display name |
| `RUN_MINUTES` | `25` | Maximum retry-loop duration |
| `RETRY_INTERVAL_SECONDS` | `60` | Minimum enforced retry pause |
| `SMTP_HOST` | `smtp.gmail.com` | SMTP server |
| `SMTP_PORT` | `587` | SMTP port; 465 uses SSL, others use STARTTLS |

Only `VM.Standard.A1.Flex` is permitted. Default attempts are 2 OCPU / 12 GB, then 1 OCPU / 6 GB. The program rejects other shapes, sizes above 4 OCPUs / 24 GB, invalid RAM ratios, and boot volumes above 200 GB. **Always Free eligibility is not a guarantee of zero charges.** Ensure total tenancy compute and block-storage usage stays within current Oracle allowances.

## Optional local secrets helper

Copy `.env.example` to `.env`, replace fake values, and keep `.env` out of Git. Install and authenticate GitHub CLI (`gh`), select the target repository with `gh repo set-default`, then run:

```bash
chmod +x scripts/set_github_secrets.sh
./scripts/set_github_secrets.sh .env
```

The helper uploads secrets and variables without printing their values. Treat `.env` and private key files as sensitive.

## Run modes

Go to **Actions → OCI_A1VM → Run workflow**:

- **check:** Validates OCI configuration, lists availability domains, checks for an existing instance and finds subnet/image. It does not launch.
- **test-email:** Sends a test email; requires `SMTP_USER` and `SMTP_PASS`.
- **run:** Attempts instance creation for up to 25 minutes.

The workflow runs on a 12-minute UTC schedule. Its job timeout is 35 minutes. When an instance is accepted, the workflow disables itself and sends an email if SMTP is configured. Since the retry window exceeds the schedule interval, scheduled runs may queue.

## Security notes

- Never commit `.env`, API private keys or SSH private keys.
- Prefer a private repository if you do not want workflow configuration and logs visible publicly.
- Logs redact sensitive patterns and do not print raw OCI response bodies or tracebacks.
- The workflow token needs `actions: write` permission to disable the workflow after success.
- Never paste private keys into issues or public discussions.

See [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) for diagnostics.
