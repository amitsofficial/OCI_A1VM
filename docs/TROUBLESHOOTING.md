# Troubleshooting

| Log message | Meaning | What to do |
|---|---|---|
| `out of capacity` / `out of host capacity` | Oracle has no free A1 host capacity in that AD/size. This is common in popular regions. | Leave the scheduled workflow enabled; it retries on the next run. |
| `429 TooManyRequests; backing off` | Oracle API throttling. | The script pauses for three retry intervals (180 seconds with the default 60-second interval) and then tries again. |
| `service limit reached` | The tenancy or region reached a service limit. | Review OCI limits and quotas; try another eligible size or region. |
| `400 InvalidParameter` | A launch parameter may not be valid for that AD, subnet, image or shape. | Run check mode and verify subnet, image, AD and shape settings. |
| `401` / login failure | OCI rejected authentication. | Recreate/check the API key, fingerprint, user OCID and tenancy OCID. |
| `404` / wrong OCID | A referenced OCI resource or identity could not be found. | Verify OCIDs and that the selected region/compartment is correct. |
| `Missing required settings` | One or more required secrets are absent. | Add all required GitHub repository secrets. |
| `OCI private key is not a valid PEM` | Private key content is malformed or not a PEM key. | Upload the complete API private key; avoid truncation and preserve PEM headers. |
| `SSH public key must start with ssh- or ecdsa-` | The SSH public key is not in a supported public-key format. | Provide the `.pub` public key, not the private key. |
| `No AVAILABLE public subnet found` | No usable public subnet was discovered. | Create/select an AVAILABLE subnet with public IP assignment permitted, or set `OCI_SUBNET_OCID`. |
| `No AVAILABLE Canonical Ubuntu 24.04 image found` | No matching image is available for the selected shape/architecture. | Verify region and shape, or set a valid `OCI_IMAGE_OCID`. |
| SMTP authentication error | The mail provider rejected the username/password. | For Gmail, use an app password and check `SMTP_USER` and `SMTP_PASS`. |
| SMTP connection or timeout error | The runner could not reach the SMTP server or port. | Check host, port, provider security settings and credentials. |
| `Workflow disable returned HTTP 403` | GitHub token lacks permission to disable workflows. | Ensure workflow permissions include `actions: write`; check repository policy. |
| Instance created but no IP in the email | OCI did not expose a public IP before the lookup deadline, or the VNIC has none. | Check the instance VNIC and subnet; assign a public IP if appropriate. |
| `Workflow disabled` and schedule is not running | Successful creation disabled the workflow by design. | Re-enable the workflow in Actions only if you intend to run it again. |
| Runs queued because of concurrency lock | Another run in the `OCI_A1VM` group is active. | Wait for it to finish; do not enable cancellation. |
| Job cancelled at timeout | The GitHub 35-minute job limit was reached. | Check the 35-minute job timeout, the configured 25-minute retry budget, and whether OCI launch/wait calls are unusually slow. |
| `RUN_MINUTES is 12 or more` warning | A run may overlap the next 12-minute scheduled run. | A 25-minute run budget is intentionally longer than the 12-minute schedule; concurrency serializes runs, so some scheduled runs may queue or be superseded while one is pending. |

## Diagnostic steps

1. **Check mode:** Actions → OCI_A1VM → Run workflow → mode **check**. This validates the OCI setup, lists availability domains, checks for an existing instance and identifies the subnet/image without launching anything.
2. **Test-email mode:** Run workflow again and choose **test-email**. Confirm `SMTP_USER` and `SMTP_PASS` are configured.
3. **Read the log:** Open the workflow run and inspect the concise status lines. Logs intentionally redact OCIDs, IP addresses, email addresses, fingerprints and keys. Never paste private keys into an issue or public discussion.
