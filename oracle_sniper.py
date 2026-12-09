#!/usr/bin/env python3
"""Safely retry Oracle Cloud A1 instance creation from GitHub Actions."""

from __future__ import annotations

import argparse
import os
import re
import smtplib
import ssl
import tempfile
import time
import traceback
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import oci
import requests
from oci.exceptions import ServiceError

WORKFLOW_FILE = "OCI_A1VM.yml"
_SECRET_VALUES: set = set()


class FatalError(Exception):
    """An unrecoverable configuration or Oracle API error."""


@dataclass
class Settings:
    """Validated runtime configuration."""

    user_ocid: str
    tenancy_ocid: str
    fingerprint: str
    private_key: str
    ssh_public_key: str
    region: str
    compartment_ocid: str
    shape: str
    shape_configs: List[Tuple[int, int]]
    boot_volume_gb: int
    display_name: str
    run_minutes: int
    retry_interval: int
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_pass: str
    email_to: str
    subnet_ocid: str
    image_ocid: str
    availability_domain: str
    key_passphrase: str


@dataclass
class LaunchResult:
    """Details of a successfully created instance."""

    instance: object
    size: Optional[Tuple[int, int]]
    image_name: str


def register_secret(value: str) -> None:
    if value and len(value) >= 4:
        _SECRET_VALUES.add(value)


def redact(message: object) -> str:
    """Remove credentials and identifying network/account data from log text."""
    text = str(message)
    text = re.sub(r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----",
                  "<redacted>", text, flags=re.DOTALL)
    text = re.sub(r"(?m)^(?:ssh-|ecdsa-)[A-Za-z0-9+/=._-]+(?:\s+[^\n]*)?$",
                  "<redacted>", text)
    text = re.sub(r"ocid1\.[A-Za-z0-9._-]+", "<redacted>", text, flags=re.I)
    text = re.sub(r"\b(?:[0-9A-Fa-f]{2}:){7,}[0-9A-Fa-f]{2}\b", "<redacted>", text)
    text = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "<redacted>", text)
    text = re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "<redacted>", text)
    text = re.sub(r"https?://\S+", "<redacted>", text, flags=re.I)
    text = re.sub(r"(?i)opc-request-id\s*[:=]\s*\S+", "opc-request-id=<redacted>", text)
    for secret in sorted(_SECRET_VALUES, key=len, reverse=True):
        text = text.replace(secret, "<redacted>")
    return text


def log(message: object) -> None:
    """Print a single sanitized log line."""
    for line in str(message).splitlines() or [""]:
        print(redact(line), flush=True)


def write_summary(message: str) -> None:
    """Append a concise status indicator to the GitHub Actions run summary."""
    summary_path = os.getenv("GITHUB_STEP_SUMMARY", "")
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as summary:
                summary.write(message.rstrip() + "\n")
        except OSError:
            log("Could not write the GitHub Actions run summary.")


def normalize_pem(value: str) -> str:
    """Convert escaped newline sequences in a PEM value into real newlines."""
    return value.replace("\\n", "\n").strip()


def load_dotenv(path: str = ".env") -> None:
    """Load simple KEY=VALUE entries without overriding existing environment."""
    env_path = Path(path)
    if not env_path.is_file():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        else:
            value = re.sub(r"\s+#.*$", "", value).rstrip()
        if key and key not in os.environ:
            os.environ[key] = value


def parse_shape_configs(value: str) -> List[Tuple[int, int]]:
    """Parse comma-separated OCPU:RAM_GB pairs."""
    if not value.strip():
        raise FatalError("SHAPE_CONFIGS is empty.")
    parsed: List[Tuple[int, int]] = []
    for item in value.split(","):
        parts = item.strip().split(":")
        if len(parts) != 2:
            raise FatalError("Invalid SHAPE_CONFIGS; use OCPU:RAM_GB pairs.")
        try:
            cpu, ram = int(parts[0].strip()), int(parts[1].strip())
        except ValueError as exc:
            raise FatalError("SHAPE_CONFIGS values must be numeric.") from exc
        if cpu < 1 or ram < 1:
            raise FatalError("SHAPE_CONFIGS values must be positive.")
        parsed.append((cpu, ram))
    return parsed


def validate_always_free_config(shape: str, configs: List[Tuple[int, int]], boot_volume_gb: int) -> None:
    """Fail closed unless configuration stays within Always Free A1 limits."""
    if shape != "VM.Standard.A1.Flex":
        raise FatalError("Only VM.Standard.A1.Flex (Always Free eligible) is permitted; paid shapes are blocked.")
    if not configs:
        raise FatalError("At least one Always Free A1 size must be configured.")
    for cpu, ram in configs:
        if cpu < 1 or cpu > 4 or ram != cpu * 6 or ram > 24:
            raise FatalError("A1 size is outside Always Free limits: use 1-4 OCPUs with 6 GB RAM per OCPU (maximum 4 OCPUs/24 GB).")
    if boot_volume_gb < 50 or boot_volume_gb > 200:
        raise FatalError("BOOT_VOLUME_GB must be between 50 and 200 GB to stay within the Always Free block-volume allowance.")


def size_label(shape: str, size: Optional[Tuple[int, int]]) -> str:
    """Return a readable size label for Flex and fixed shapes."""
    if not shape.endswith(".Flex"):
        return "fixed size"
    if size is None:
        return "unspecified size"
    return f"{size[0]} OCPU/{size[1]} GB"


def _secret_or_file(name: str, file_name: str) -> str:
    value = os.getenv(name, "")
    if not value:
        path = os.getenv(file_name, "")
        if path:
            try:
                value = Path(path).expanduser().read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise FatalError(f"Could not read {file_name} file.") from exc
    return value


def load_settings() -> Settings:
    """Read and validate all environment configuration in one pass."""
    private_key = normalize_pem(_secret_or_file("OCI_PRIVATE_KEY", "OCI_PRIVATE_KEY_FILE"))
    ssh_key = _secret_or_file("SSH_PUBLIC_KEY", "SSH_PUBLIC_KEY_FILE").strip()
    required = {
        "OCI_USER_OCID": os.getenv("OCI_USER_OCID", ""),
        "OCI_TENANCY_OCID": os.getenv("OCI_TENANCY_OCID", ""),
        "OCI_FINGERPRINT": os.getenv("OCI_FINGERPRINT", ""),
        "OCI_PRIVATE_KEY or OCI_PRIVATE_KEY_FILE": private_key,
        "SSH_PUBLIC_KEY or SSH_PUBLIC_KEY_FILE": ssh_key,
    }
    for value in required.values():
        register_secret(value)
    for name in ("OCI_USER_OCID", "OCI_TENANCY_OCID", "OCI_FINGERPRINT"):
        register_secret(os.getenv(name, ""))
    for name in ("OCI_KEY_PASSPHRASE", "SMTP_USER", "SMTP_PASS", "EMAIL_TO",
                 "OCI_COMPARTMENT_OCID", "OCI_SUBNET_OCID", "OCI_IMAGE_OCID",
                 "OCI_AVAILABILITY_DOMAIN"):
        register_secret(os.getenv(name, ""))
    missing = [name for name, value in required.items() if not value]
    if missing:
        raise FatalError("Missing required settings: " + ", ".join(missing))
    if "PRIVATE KEY" not in private_key:
        raise FatalError("OCI private key is not a valid PEM private key.")
    if not (ssh_key.startswith("ssh-") or ssh_key.startswith("ecdsa-")):
        raise FatalError("SSH public key must start with ssh- or ecdsa-.")
    try:
        shape = os.getenv("SHAPE", "VM.Standard.A1.Flex")
        configs = parse_shape_configs(os.getenv("SHAPE_CONFIGS", "2:12,1:6"))
        boot_volume_gb = int(os.getenv("BOOT_VOLUME_GB", "100"))
        validate_always_free_config(shape, configs, boot_volume_gb)
        retry = max(60, int(os.getenv("RETRY_INTERVAL_SECONDS", "60")))
        settings = Settings(
            user_ocid=os.environ["OCI_USER_OCID"], tenancy_ocid=os.environ["OCI_TENANCY_OCID"],
            fingerprint=os.environ["OCI_FINGERPRINT"], private_key=private_key, ssh_public_key=ssh_key,
            region=os.getenv("OCI_REGION", "ap-mumbai-1"),
            compartment_ocid=os.getenv("OCI_COMPARTMENT_OCID") or os.environ["OCI_TENANCY_OCID"],
            shape=shape, shape_configs=configs, boot_volume_gb=boot_volume_gb,
            display_name=os.getenv("DISPLAY_NAME", "free-arm-server"),
            run_minutes=int(os.getenv("RUN_MINUTES", "25")), retry_interval=retry,
            smtp_host=os.getenv("SMTP_HOST", "smtp.gmail.com"), smtp_port=int(os.getenv("SMTP_PORT", "587")),
            smtp_user=os.getenv("SMTP_USER", ""), smtp_pass=os.getenv("SMTP_PASS", ""),
            email_to=os.getenv("EMAIL_TO") or os.getenv("SMTP_USER", ""),
            subnet_ocid=os.getenv("OCI_SUBNET_OCID", ""), image_ocid=os.getenv("OCI_IMAGE_OCID", ""),
            availability_domain=os.getenv("OCI_AVAILABILITY_DOMAIN", ""),
            key_passphrase=os.getenv("OCI_KEY_PASSPHRASE", ""),
        )
    except ValueError as exc:
        raise FatalError("Numeric settings such as RUN_MINUTES, SMTP_PORT or BOOT_VOLUME_GB are invalid.") from exc
    for secret in (settings.private_key, settings.key_passphrase, settings.ssh_public_key,
                   settings.smtp_user, settings.smtp_pass, settings.email_to,
                   settings.user_ocid, settings.tenancy_ocid, settings.fingerprint):
        register_secret(secret)
    if settings.run_minutes < 1:
        raise FatalError("RUN_MINUTES must be at least 1.")
    validate_always_free_config(settings.shape, settings.shape_configs, settings.boot_volume_gb)
    return settings


def classify(error: ServiceError) -> str:
    """Classify OCI errors into retry/fatal handling categories."""
    status = getattr(error, "status", None)
    code = str(getattr(error, "code", "") or "")
    message = str(getattr(error, "message", "") or "")
    combined = f"{code} {message}".lower()
    if status == 429 or "toomanyrequests" in combined:
        return "rate"
    if "out of host capacity" in combined or "out of capacity" in combined:
        return "capacity"
    if "limitexceeded" in combined or "service limit" in combined:
        return "limit"
    if status in (401, 403, 404):
        return "fatal"
    return "retry"


def _oci_config(settings: Settings, key_path: str) -> Dict[str, str]:
    return {
        "user": settings.user_ocid, "tenancy": settings.tenancy_ocid,
        "fingerprint": settings.fingerprint, "key_file": key_path,
        "pass_phrase": settings.key_passphrase, "region": settings.region,
    }


def _all(list_func, *args, **kwargs):
    """Fetch every page from an OCI list operation."""
    return oci.pagination.list_call_get_all_results(list_func, *args, **kwargs).data


def find_instance(compute, compartment: str, display_name: str):
    """Find an instance by display name; return None on lookup errors."""
    try:
        instances = _all(compute.list_instances, compartment)
        for instance in instances:
            if instance.display_name == display_name and instance.lifecycle_state not in ("TERMINATED", "TERMINATING"):
                return instance
    except Exception:
        return None
    return None


def find_subnet(vcn_client, compartment: str, subnet_ocid: str):
    """Find a usable public subnet, preferring names containing 'public'."""
    if subnet_ocid:
        subnet = vcn_client.get_subnet(subnet_ocid).data
        if subnet.lifecycle_state != "AVAILABLE":
            raise FatalError("Configured subnet is not AVAILABLE.")
        return subnet
    candidates = []
    for vcn in _all(vcn_client.list_vcns, compartment):
        for subnet in _all(vcn_client.list_subnets, compartment, vcn_id=vcn.id):
            if (subnet.lifecycle_state == "AVAILABLE"
                    and not subnet.prohibit_public_ip_on_vnic):
                candidates.append(subnet)
    if not candidates:
        raise FatalError("No AVAILABLE public subnet found in the compartment.")
    candidates.sort(key=lambda item: ("public" not in (item.display_name or "").lower(), item.display_name or ""))
    return candidates[0]


def find_image(compute, compartment: str, shape: str, image_ocid: str):
    """Select an explicitly configured image or newest suitable Canonical Ubuntu 24.04."""
    if image_ocid:
        return compute.get_image(image_ocid).data
    arm = ".A1." in shape or ".A2." in shape
    images = _all(compute.list_images, compartment, operating_system="Canonical Ubuntu",
         operating_system_version="24.04")
    suitable = []
    for image in images:
        name = (image.display_name or "")
        if image.lifecycle_state != "AVAILABLE" or "minimal" in name.lower():
            continue
        if arm and "aarch64" not in name.lower() and "arm" not in name.lower():
            continue
        suitable.append(image)
    if not suitable:
        raise FatalError("No AVAILABLE Canonical Ubuntu 24.04 image found for this shape.")
    return max(suitable, key=lambda item: item.time_created)


def disable_workflow() -> None:
    """Disable this workflow after success; failures never abort the success path."""
    repository = os.getenv("GITHUB_REPOSITORY", "")
    token = os.getenv("GITHUB_TOKEN", "")
    if not (os.getenv("GITHUB_ACTIONS") == "true" and repository and token):
        log("Outside GitHub Actions or missing workflow token; skipping workflow disable.")
        return
    url = f"https://api.github.com/repos/{repository}/actions/workflows/{WORKFLOW_FILE}/disable"
    try:
        response = requests.put(url, headers={"Authorization": f"Bearer {token}",
                                              "Accept": "application/vnd.github+json"},
                                timeout=15)
        if response.status_code not in (200, 204):
            log(f"Workflow disable returned HTTP {response.status_code}.")
        else:
            log("Workflow disabled.")
    except requests.RequestException:
        log("Workflow disable request failed due to a network error.")


def send_email(settings: Settings, subject: str, body: str) -> None:
    """Send a plain-text email using SSL on 465 or STARTTLS otherwise."""
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings.smtp_user
    message["To"] = settings.email_to
    message.set_content(body)
    context = ssl.create_default_context()
    if settings.smtp_port == 465:
        with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=30, context=context) as server:
            server.login(settings.smtp_user, settings.smtp_pass)
            server.send_message(message)
    else:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(settings.smtp_user, settings.smtp_pass)
            server.send_message(message)


def send_status_email(settings: Settings, subject: str, body: str) -> bool:
    """Send a status notification when SMTP is configured; never fail the deployment."""
    if not (settings.smtp_user and settings.smtp_pass and settings.email_to):
        log("SMTP is not fully configured; status email was not sent.")
        return False
    try:
        send_email(settings, subject, body)
        log("Status notification email sent.")
        return True
    except Exception as exc:
        log(f"Status email attempt failed: {type(exc).__name__}.")
        return False


def notify(settings: Settings, instance, size: Optional[Tuple[int, int]], image_name: str,
           subnet, compute, vcn_client) -> bool:
    """Wait for RUNNING, discover public IP and email the connection details."""
    smtp_configured = bool(settings.smtp_user and settings.smtp_pass and settings.email_to)
    current = instance
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline and current.lifecycle_state != "RUNNING":
        time.sleep(min(5, max(0, deadline - time.monotonic())))
        try:
            current = compute.get_instance(current.id).data
        except Exception:
            continue
    public_ip = ""
    ip_deadline = time.monotonic() + 60
    while time.monotonic() < ip_deadline and not public_ip:
        try:
            attachments = _all(compute.list_vnic_attachments, settings.compartment_ocid, instance_id=current.id)
            for attachment in attachments:
                vnic = vcn_client.get_vnic(attachment.vnic_id).data
                if vnic.public_ip:
                    public_ip = vnic.public_ip
                    break
        except Exception:
            pass
        if not public_ip:
            time.sleep(min(5, max(0, ip_deadline - time.monotonic())))
    if not smtp_configured:
        log("SMTP is not configured; no email was sent.")
        return True
    username = "ubuntu" if "ubuntu" in image_name.lower() else "opc"
    size = size_label(settings.shape, size)
    ip_line = public_ip if public_ip else "Public IP has not been assigned yet."
    ssh_line = f"ssh -i oci_ssh {username}@{public_ip}" if public_ip else "Assign/check a public IP, then connect with: ssh -i oci_ssh USER@PUBLIC_IP"
    body = (
        f"Instance name: {settings.display_name}\nRegion: {settings.region}\n"
        f"Shape: {settings.shape}\nSize: {size}\nImage: {image_name}\n"
        f"Public IP: {ip_line}\nInstance OCID: {current.id}\n"
        f"SSH command: {ssh_line}\nThe GitHub Actions workflow was disabled after launch.\n"
    )
    try:
        send_email(settings, f"OCI_A1VM instance created: {settings.display_name}", body)
        log("Instance notification email sent.")
        return True
    except Exception as exc:
        log(f"Email attempt failed: {type(exc).__name__}.")
        return False


def run_check(settings: Settings, identity, compute, vcn_client, ads) -> int:
    """Validate credentials and report the selected resources without launching."""
    # main() has already validated the complete OCI config and key file.
    log(f"Login configuration validated for region {settings.region}.")
    log("Availability domains: " + ", ".join(ad.name for ad in ads))
    existing = find_instance(compute, settings.compartment_ocid, settings.display_name)
    log("Existing instance named DISPLAY_NAME: " + ("yes" if existing else "no"))
    subnet = find_subnet(vcn_client, settings.compartment_ocid, settings.subnet_ocid)
    image = find_image(compute, settings.compartment_ocid, settings.shape, settings.image_ocid)
    log(f"Public subnet selected: {subnet.display_name or 'configured subnet'}")
    log(f"Using image: {image.display_name}")
    sizes = settings.shape_configs if ".Flex" in settings.shape else [None]
    for size in sizes:
        log(f"Region {settings.region} | {settings.shape} | trying: {size_label(settings.shape, size)}")
    log("Check complete. No instance was launched.")
    return 0


def sniper(settings: Settings, compute, identity, vcn_client, ads, subnet, image) -> int:
    """Run bounded capacity retries until success or the run deadline."""
    existing = find_instance(compute, settings.compartment_ocid, settings.display_name)
    if existing:
        log("An active instance with DISPLAY_NAME already exists; nothing needs doing.")
        write_summary("## 🟢✓ VM already exists\n\nThe requested instance is already present. Automatic retries are stopped.")
        send_status_email(
            settings,
            f"OCI_A1VM: VM already exists - {settings.display_name}",
            f"An active instance with the requested name already exists.\nName: {settings.display_name}\nRegion: {settings.region}\nInstance OCID: {existing.id}\nLifecycle state: {existing.lifecycle_state}\nNo new VM was created.",
        )
        disable_workflow()
        return 0
    if settings.run_minutes >= 12:
        log("Warning: RUN_MINUTES is 12 or more; scheduled runs may overlap.")
    log(f"Using image: {image.display_name}")
    ad_names = [settings.availability_domain] if settings.availability_domain else [ad.name for ad in ads]
    if subnet.availability_domain:
        ad_names = [subnet.availability_domain]
    sizes = settings.shape_configs if ".Flex" in settings.shape else [None]
    for size in sizes:
        log(f"Region {settings.region} | {settings.shape} | trying: {size_label(settings.shape, size)}")
    deadline = time.monotonic() + settings.run_minutes * 60
    round_no = 0
    while time.monotonic() < deadline:
        round_no += 1
        rate_limited = False
        for size in sizes:
            for ad in ad_names:
                if time.monotonic() >= deadline:
                    break
                try:
                    shape_config = None
                    if size is not None:
                        shape_config = oci.core.models.LaunchInstanceShapeConfigDetails(
                            ocpus=size[0], memory_in_gbs=size[1])
                    details = oci.core.models.LaunchInstanceDetails(
                        availability_domain=ad, compartment_id=settings.compartment_ocid,
                        display_name=settings.display_name, shape=settings.shape,
                        shape_config=shape_config,
                        create_vnic_details=oci.core.models.CreateVnicDetails(
                            subnet_id=subnet.id, assign_public_ip=True),
                        source_details=oci.core.models.InstanceSourceViaImageDetails(
                            source_type="image", image_id=image.id,
                            boot_volume_size_in_gbs=settings.boot_volume_gb),
                        metadata={"ssh_authorized_keys": settings.ssh_public_key},
                    )
                    response = compute.launch_instance(details)
                    instance = response.data
                    result = LaunchResult(instance, size, image.display_name)
                    write_summary(f"## 🟢✓ VM CREATED\n\n- **Name:** {settings.display_name}\n- **Region:** {settings.region}\n- **Size:** {size_label(settings.shape, size)}\n- **Lifecycle state:** {instance.lifecycle_state}\n\nAutomatic retries are stopped after successful creation.")
                    disable_workflow()
                    return 0 if notify(settings, instance, size, image.display_name, subnet, compute, vcn_client) else 1
                except ServiceError as exc:
                    category = classify(exc)
                    label = size_label(settings.shape, size)
                    if category == "rate":
                        log(f"#{round_no} {label}: 429 TooManyRequests; waiting 120 seconds before retry.")
                        rate_limited = True
                        break
                    if category == "capacity":
                        log(f"#{round_no} {label}: out of capacity")
                        time.sleep(2)
                        continue
                    if category == "limit":
                        log(f"#{round_no} {label}: service limit reached; skipping size.")
                        break
                    if category == "fatal":
                        raise FatalError("Oracle authentication/authorization/resource lookup failed (401, 403 or 404). Check the key, user and OCIDs.")
                    log(f"#{round_no} {label}: OCI error status={getattr(exc, 'status', 'unknown')} code={getattr(exc, 'code', 'unknown')}.")
                    found = find_instance(compute, settings.compartment_ocid, settings.display_name)
                    if found:
                        disable_workflow()
                        return 0 if notify(settings, found, size, image.display_name, subnet, compute, vcn_client) else 1
                    time.sleep(2)
                except Exception as exc:
                    log(f"#{round_no}: network or launch error ({type(exc).__name__}).")
                    found = find_instance(compute, settings.compartment_ocid, settings.display_name)
                    if found:
                        disable_workflow()
                        return 0 if notify(settings, found, size, image.display_name, subnet, compute, vcn_client) else 1
                    time.sleep(2)
            if rate_limited:
                break
        if time.monotonic() < deadline:
            delay = 120 if rate_limited else settings.retry_interval
            time.sleep(min(delay, max(0, deadline - time.monotonic())))
    log("No capacity this run. The next scheduled run will keep trying.")
    write_summary("## 🔵✓ Waiting for Oracle capacity\n\nNo VM was created in this run. The next scheduled run will retry.")
    send_status_email(
        settings,
        f"OCI_A1VM: Waiting for Oracle capacity - {settings.display_name}",
        f"Oracle Cloud did not have capacity during this run.\nName: {settings.display_name}\nRegion: {settings.region}\nShape: {settings.shape}\nRequested sizes: {', '.join(size_label(settings.shape, size) for size in sizes)}\nThe next scheduled run will retry.",
    )
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point; argv is injectable for tests."""
    parser = argparse.ArgumentParser(description="Retry Oracle Cloud A1 instance creation.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="Validate setup without launching.")
    modes.add_argument("--test-email", action="store_true", help="Send a test email and exit.")
    args = parser.parse_args(argv)
    load_dotenv()
    try:
        if args.test_email:
            user, password = os.getenv("SMTP_USER", ""), os.getenv("SMTP_PASS", "")
            if not user or not password:
                raise FatalError("--test-email requires SMTP_USER and SMTP_PASS.")
            register_secret(user)
            register_secret(password)
            recipient = os.getenv("EMAIL_TO") or user
            register_secret(recipient)
            # Email diagnostics intentionally do not require OCI credentials.
            mail_settings = Settings(
                user_ocid="", tenancy_ocid="", fingerprint="", private_key="",
                ssh_public_key="", region=os.getenv("OCI_REGION", "ap-mumbai-1"),
                compartment_ocid="", shape=os.getenv("SHAPE", "VM.Standard.A1.Flex"),
                shape_configs=[], boot_volume_gb=100, display_name="free-arm-server",
                run_minutes=25, retry_interval=60,
                smtp_host=os.getenv("SMTP_HOST", "smtp.gmail.com"),
                smtp_port=int(os.getenv("SMTP_PORT", "587")),
                smtp_user=user, smtp_pass=password, email_to=recipient,
                subnet_ocid="", image_ocid="", availability_domain="", key_passphrase="",
            )
            send_email(mail_settings, "OCI_A1VM test email", "Your OCI_A1VM SMTP test email succeeded.")
            log("Test email sent.")
            return 0
        settings = load_settings()
        fd, key_path = tempfile.mkstemp(prefix="oci_a1vm_key_")
        try:
            os.chmod(key_path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as key_file:
                key_file.write(settings.private_key)
            config = _oci_config(settings, key_path)
            oci.config.validate_config(config)
            identity = oci.identity.IdentityClient(config)
            compute = oci.core.ComputeClient(config)
            vcn_client = oci.core.VirtualNetworkClient(config)
            ads = _all(identity.list_availability_domains, settings.tenancy_ocid)
            if settings.availability_domain:
                ads = [ad for ad in ads if ad.name == settings.availability_domain]
                if not ads:
                    raise FatalError("Configured availability domain was not found.")
            if args.check:
                return run_check(settings, identity, compute, vcn_client, ads)
            existing = find_instance(compute, settings.compartment_ocid, settings.display_name)
            if existing:
                log("An active instance with DISPLAY_NAME already exists; nothing needs doing.")
                write_summary("## 🟢✓ VM already exists\n\nThe requested instance is already present. Automatic retries are stopped.")
                send_status_email(
                    settings,
                    f"OCI_A1VM: VM already exists - {settings.display_name}",
                    f"An active instance with the requested name already exists.\nName: {settings.display_name}\nRegion: {settings.region}\nInstance OCID: {existing.id}\nLifecycle state: {existing.lifecycle_state}\nNo new VM was created.",
                )
                disable_workflow()
                return 0
            subnet = find_subnet(vcn_client, settings.compartment_ocid, settings.subnet_ocid)
            image = find_image(compute, settings.compartment_ocid, settings.shape, settings.image_ocid)
            return sniper(settings, compute, identity, vcn_client, ads, subnet, image)
        finally:
            try:
                os.unlink(key_path)
            except OSError:
                pass
    except FatalError as exc:
        log(f"Fatal: {exc}")
        return 1
    except ServiceError as exc:
        log(f"Fatal Oracle error: status={getattr(exc, 'status', 'unknown')} code={getattr(exc, 'code', 'unknown')}.")
        return 1
    except Exception as exc:
        log(f"Unexpected error: {type(exc).__name__}: {exc}")
        for trace_line in traceback.format_exc().splitlines():
            log(trace_line)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())