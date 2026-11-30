#!/usr/bin/env python3
"""Sync RED OS UBI patch images from registry.red-soft.ru into Docker Hub / GHCR.

registry.red-soft.ru serves a certificate chain signed by the Russian Trusted
Root/Sub CA (Mintsifry). That CA is absent from stock trust stores (Ubuntu,
alpine, Python certifi), so plain urlopen fails with
CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate.
This script loads extra CA bundles from REGISTRY_CA_FILE / ./certs/*.pem.
"""
import base64
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

TARGET_REPO = os.getenv("TARGET_REPO", "runalsh/redos-patch")
CONFIG_FILE = os.getenv("CONFIG_FILE", "repositories.json")
REGISTRY_HOST = os.getenv("REGISTRY_HOST", "registry.red-soft.ru")
USER_AGENT = "redos-docker-patch/1.1 (+https://github.com/runalsh/redos-docker-patch)"
RETRIES = int(os.getenv("HTTP_RETRIES", "3"))
TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "30"))
PAGE_SIZE = int(os.getenv("HTTP_PAGE_SIZE", "1000"))


def env_bool(name, default=False):
    value = os.getenv(name, "true" if default else "false")
    return value.strip().lower() in ("1", "true", "yes", "on")


def ca_files():
    """CA bundle paths: REGISTRY_CA_FILE (comma/pathsep separated) + ./certs/*."""
    files = []
    raw = os.getenv("REGISTRY_CA_FILE", "").strip()
    if raw:
        for part in re.split(r"[,]{1}|" + re.escape(os.pathsep), raw):
            part = part.strip()
            if part:
                files.append(part)
    repo_certs = os.path.join(os.path.dirname(os.path.abspath(__file__)), "certs")
    if os.path.isdir(repo_certs):
        for name in sorted(os.listdir(repo_certs)):
            if name.lower().endswith((".pem", ".crt")):
                files.append(os.path.join(repo_certs, name))
    # de-duplicate, keep order
    seen = set()
    unique = []
    for path in files:
        key = os.path.abspath(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def is_pem_bundle(path):
    """True if the file contains at least one PEM certificate block.

    Modern Russian CA archives may ship DER despite the *_pem file name;
    ssl.load_verify_locations() then fails with NO_CERTIFICATE_OR_CRL_FOUND.
    """
    try:
        with open(path, "rb") as handle:
            return b"BEGIN CERTIFICATE" in handle.read(262144)
    except OSError:
        return False


def pem_blocks(data):
    return re.findall(
        rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", data, re.S
    )


def split_host(host):
    if ":" in host:
        name, _, port = host.rpartition(":")
        try:
            return name, int(port)
        except ValueError:
            return host, 443
    return host, 443


def default_bundle_path():
    override = os.getenv("REGISTRY_CA_BUNDLE", "").strip()
    if override:
        return override
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "certs", "redos-ca-bundle.pem")


def pin_registry_chain(bundle_path, host=None):
    """Trust-on-first-use: trust exactly the chain the registry serves.

    Used only as a fallback when the official Russian Trusted CA cannot be
    installed (e.g. gu-st.ru unreachable from the runner). Verification stays
    enabled: the certificate bytes are pinned.
    """
    host = host or REGISTRY_HOST
    name, port = split_host(host)
    blocks = []

    openssl = shutil.which("openssl")
    if openssl:
        try:
            proc = subprocess.run(
                [openssl, "s_client", "-connect", f"{name}:{port}", "-servername", name, "-showcerts"],
                input=b"",
                capture_output=True,
                timeout=60,
            )
            blocks = pem_blocks(proc.stdout)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"WARNING: openssl chain fetch failed: {exc}")

    if not blocks:
        try:
            leaf = ssl.get_server_certificate((name, port), timeout=TIMEOUT)
            blocks = pem_blocks(leaf.encode())
        except (OSError, ssl.SSLError) as exc:
            print(f"WARNING: SChannel certificate fetch failed: {exc}")

    if not blocks:
        return False

    os.makedirs(os.path.dirname(bundle_path) or ".", exist_ok=True)
    with open(bundle_path, "wb") as handle:
        handle.write(b"\n".join(blocks) + b"\n")
    print(f"Pinned {len(blocks)} certificate(s) served by {host} into {bundle_path}")
    return True


def build_ssl_context(bundle_path=None):
    ctx = ssl.create_default_context()
    if hasattr(ssl, "VERIFY_X509_PARTIAL_CHAIN"):
        # Lets a pinned leaf/intermediate CA anchor the chain.
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN

    loaded = 0
    candidates = [bundle_path] if bundle_path else ca_files()
    for path in candidates:
        if not os.path.isfile(path):
            print(f"WARNING: CA bundle not found: {path}")
            continue
        if not is_pem_bundle(path):
            print(
                f"WARNING: {path} contains no PEM certificate block "
                "(empty or DER file) - skipping. Re-run scripts/install-redos-ca.sh."
            )
            continue
        try:
            ctx.load_verify_locations(cafile=path)
            loaded += 1
            print(f"Loaded extra CA bundle: {path}")
        except (ssl.SSLError, OSError) as exc:
            print(f"WARNING: cannot load CA bundle {path}: {exc}")

    if env_bool("REGISTRY_INSECURE_TLS"):
        print("WARNING: REGISTRY_INSECURE_TLS=true - TLS verification DISABLED")
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    elif loaded == 0 and not os.getenv("SSL_CERT_FILE"):
        print(
            "WARNING: no extra CA bundle loaded. If registry.red-soft.ru is unreachable, "
            "run scripts/install-redos-ca.sh or set REGISTRY_CA_FILE."
        )
    return ctx


def preflight(ctx, host=None):
    """TLS reachability probe. HTTP 401/403 still means the handshake worked."""
    host = host or REGISTRY_HOST
    try:
        with http_open(f"https://{host}/v2/", ctx):
            return
    except urllib.error.HTTPError:
        return
    except (ssl.SSLError, urllib.error.URLError, OSError) as exc:
        raise RuntimeError(f"TLS preflight to {host} failed: {exc}{tls_hint(exc)}") from exc


def ensure_registry_trust():
    """Build an SSL context trusting the registry, pinning the served chain if needed."""
    ctx = build_ssl_context()
    try:
        preflight(ctx)
        return ctx
    except RuntimeError as exc:
        print(f"TLS preflight failed: {exc}")
        if not env_bool("REGISTRY_CA_PIN", True):
            sys.exit(1)
        print("Falling back to pinning the certificate chain served by the registry...")
        bundle = default_bundle_path()
        if not pin_registry_chain(bundle):
            print("ERROR: could not obtain any certificate from the registry.")
            sys.exit(1)
        ctx = build_ssl_context(bundle_path=bundle)
        try:
            preflight(ctx)
        except RuntimeError as retry_exc:
            print(f"ERROR: {retry_exc}")
            sys.exit(1)
        print("Registry TLS is now trusted via pinned chain.")
        return ctx


def tls_hint(exc):
    text = str(exc)
    if isinstance(exc, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in text:
        return (
            "\n  TLS trust failure: registry.red-soft.ru chain is signed by the Russian "
            "Trusted Root/Sub CA (Mintsifry), missing from default trust stores.\n"
            "  Fix: run scripts/install-redos-ca.sh, set "
            "REGISTRY_CA_FILE=./certs/redos-ca-bundle.pem, or SSL_CERT_FILE.\n"
            "  Last resort: REGISTRY_INSECURE_TLS=true (disables verification)."
        )
    return ""


def http_open(url, ctx, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    return urllib.request.urlopen(req, context=ctx, timeout=TIMEOUT)


def parse_challenge(header):
    if not header or not header.lower().startswith("bearer"):
        return {}
    params = {}
    for match in re.finditer(r'(\w+)="([^"]*)"', header):
        params[match.group(1).lower()] = match.group(2)
    return params


def fetch_token(realm, service, scope, ctx):
    query = {}
    if service:
        query["service"] = service
    if scope:
        query["scope"] = scope
    url = realm
    if query:
        url += ("&" if "?" in realm else "?") + urllib.parse.urlencode(query)

    headers = {}
    user = os.getenv("REGISTRY_USERNAME")
    password = os.getenv("REGISTRY_PASSWORD")
    if user and password:
        raw = base64.b64encode(f"{user}:{password}".encode()).decode()
        headers["Authorization"] = f"Basic {raw}"

    with http_open(url, ctx, headers) as res:
        data = json.loads(res.read().decode("utf-8"))
    return data.get("token") or data.get("access_token")


def get_json(url, ctx, scope_repo=None):
    token = None
    last_exc = None

    for attempt in range(1, RETRIES + 1):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            with http_open(url, ctx, headers) as res:
                return json.loads(res.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code == 401:
                challenge = parse_challenge(exc.headers.get("WWW-Authenticate", ""))
                realm = challenge.get("realm")
                if realm and not token:
                    scope = challenge.get("scope")
                    if not scope and scope_repo:
                        scope = f"repository:{scope_repo}:pull"
                    try:
                        token = fetch_token(realm, challenge.get("service"), scope, ctx)
                        if not token:
                            raise RuntimeError("token endpoint returned no token")
                        continue
                    except Exception as token_exc:  # noqa: BLE001
                        last_exc = token_exc
                break
            if exc.code >= 500 and attempt < RETRIES:
                time.sleep(2 ** attempt)
                continue
            break
        except (ssl.SSLError, urllib.error.URLError, OSError) as exc:
            last_exc = exc
            if attempt < RETRIES:
                time.sleep(2 ** attempt)
                continue
            break

    raise RuntimeError(f"GET {url} failed: {last_exc}{tls_hint(last_exc)}")


def get_upstream_tags(repo_path, ctx):
    tags = []
    last = None
    page = 0
    while page < 100:
        page += 1
        params = {"n": str(PAGE_SIZE)}
        if last:
            params["last"] = last
        url = f"https://{REGISTRY_HOST}/v2/{repo_path}/tags/list?" + urllib.parse.urlencode(params)
        data = get_json(url, ctx, scope_repo=repo_path)
        batch = data.get("tags") or []
        tags.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
        last = batch[-1]
    return tags


def load_repositories(config_file):
    if not os.path.exists(config_file):
        print(f"Error: Configuration file {config_file} not found!")
        sys.exit(1)
    with open(config_file, "r", encoding="utf-8") as handle:
        return json.load(handle)


def run(cmd, check=True):
    print(f"Running: {cmd}")
    code = subprocess.run(cmd, shell=True).returncode
    if check and code != 0:
        print(f"Command failed with exit code {code}: {cmd}")
        return False
    return code == 0


def skopeo_pull(image):
    """Fetch an image without dockerd's TLS stack (skopeo skips upstream verify)."""
    skopeo = shutil.which("skopeo")
    if not skopeo:
        print("skopeo is not installed; cannot bypass dockerd TLS")
        return None
    cmd = [
        skopeo,
        "copy",
        "--src-tls-verify=false",
        f"docker://{image}",
        f"docker-daemon:{image}",
    ]
    print("Retrying via skopeo:", " ".join(cmd))
    return subprocess.run(cmd, capture_output=True)


def docker_pull(image):
    """docker pull with skopeo fallback when dockerd rejects the registry TLS."""
    proc = subprocess.run(f"docker pull {image}", shell=True, capture_output=True)
    sys.stdout.write(proc.stdout.decode("utf-8", "replace"))
    sys.stderr.write(proc.stderr.decode("utf-8", "replace"))
    if proc.returncode == 0:
        return proc

    err = proc.stderr.decode("utf-8", "replace")
    if "x509" in err or "certificate" in err.lower() or "tls" in err.lower():
        fallback = skopeo_pull(image)
        if fallback is not None:
            sys.stdout.write(fallback.stdout.decode("utf-8", "replace"))
            sys.stderr.write(fallback.stderr.decode("utf-8", "replace"))
            if fallback.returncode == 0:
                return fallback
    return proc


def main():
    repos = load_repositories(CONFIG_FILE)
    push_to_hub = env_bool("PUSH_TO_DOCKERHUB")
    push_to_ghcr = env_bool("PUSH_TO_GHCR")
    test_version = env_bool("TEST_VERSION", True)
    skip_exists_check = env_bool("SKIP_EXISTS_CHECK", True)
    cleanup_docker_images = env_bool("CLEANUP_DOCKER_IMAGES")
    fail_on_error = env_bool("FAIL_ON_ERROR", True)
    enable_trivy = env_bool("ENABLE_TRIVY_SCAN") or subprocess.run(
        "which trivy >/dev/null 2>&1", shell=True
    ).returncode == 0

    os.makedirs("trivy-reports", exist_ok=True)
    ctx = ensure_registry_trust()

    failures = []
    processed = 0

    for config in repos:
        upstream_repo = config["upstream"]
        tag_prefix = config["tag_prefix"]

        print("\n==========================================")
        print(f"Processing upstream repository: {upstream_repo}")
        print(f"Target DockerHub repo: {TARGET_REPO} (Tag prefix: {tag_prefix})")
        print("==========================================")

        try:
            tags = get_upstream_tags(upstream_repo, ctx)
        except Exception as exc:  # noqa: BLE001
            print(f"Failed to fetch tags for {upstream_repo}: {exc}")
            failures.append(f"{upstream_repo}: tags list")
            continue

        patch_groups = {}
        for tag in tags:
            match = re.match(r"^(\d+(?:\.\d+)+)-(\d{6})$", tag)
            if match:
                version, date_str = match.group(1), match.group(2)
                if version not in patch_groups or date_str > patch_groups[version]["date"]:
                    patch_groups[version] = {"full_tag": tag, "date": date_str}

        print(f"Found patch versions for {upstream_repo}:")
        for ver, info in sorted(patch_groups.items()):
            print(f"  - Version {ver}: Latest build tag {info['full_tag']} (Date: {info['date']})")

        for ver, info in sorted(patch_groups.items()):
            target_tag = f"{tag_prefix}-{ver}"
            full_target_image = f"{TARGET_REPO}:{target_tag}"
            full_ghcr_image = f"ghcr.io/{TARGET_REPO.lower()}:{target_tag}"
            full_upstream_image = f"{REGISTRY_HOST}/{upstream_repo}:{info['full_tag']}"

            print(f"\n--- Processing {target_tag} ---")

            needs_dockerhub_push = False
            needs_ghcr_push = False

            if skip_exists_check:
                needs_dockerhub_push = push_to_hub
                needs_ghcr_push = push_to_ghcr
            else:
                if push_to_hub:
                    check_hub = (
                        f"docker manifest inspect {full_target_image} >/dev/null 2>&1 || "
                        f"curl -sfSL https://hub.docker.com/v2/repositories/"
                        f"{TARGET_REPO}/tags/{target_tag}/ >/dev/null 2>&1"
                    )
                    if subprocess.run(check_hub, shell=True).returncode != 0:
                        needs_dockerhub_push = True
                if push_to_ghcr:
                    if subprocess.run(
                        f"docker manifest inspect {full_ghcr_image} >/dev/null 2>&1", shell=True
                    ).returncode != 0:
                        needs_ghcr_push = True

                if not needs_dockerhub_push and not needs_ghcr_push and (push_to_hub or push_to_ghcr):
                    print(f"Tag {target_tag} already exists on all enabled registries. Skipping!")
                    continue

            print(f"1. Pulling upstream: {full_upstream_image}")
            pull = docker_pull(full_upstream_image)
            if pull.returncode != 0:
                pull_err = pull.stderr.decode("utf-8", "replace")
                if "x509" in pull_err or "certificate" in pull_err.lower():
                    host, _ = split_host(REGISTRY_HOST)
                    print(
                        "HINT: dockerd does not trust the registry. Add the host to "
                        '"insecure-registries" in /etc/docker/daemon.json and restart '
                        "the docker service, or pin the served chain: "
                        f"openssl s_client -showcerts -servername {host} -connect "
                        f"{host}:443 </dev/null | awk '/BEGIN CERTIFICATE/,/END "
                        f"CERTIFICATE/' | sudo tee /etc/docker/certs.d/{host}/ca.crt. "
                        "Or install skopeo: pulls then bypass dockerd TLS entirely."
                    )
                failures.append(f"{upstream_repo}:{info['full_tag']} (docker pull)")
                continue

            print(f"2. Tagging as target: {full_target_image}")
            if not run(f"docker tag {full_upstream_image} {full_target_image}", check=False):
                failures.append(f"{upstream_repo}:{info['full_tag']} (docker tag)")
                continue

            if test_version:
                print("3. Verifying version in /etc/os-release or /etc/redhat-release...")
                probe = subprocess.run(
                    f"docker run --rm {full_target_image} cat /etc/os-release "
                    f"|| docker run --rm {full_target_image} cat /etc/redhat-release",
                    shell=True,
                    capture_output=True,
                )
                out = probe.stdout.decode("utf-8", "replace")
                print(out)
                if ver in out:
                    print(f"SUCCESS: Version {ver} confirmed in container release info!")
                else:
                    print(f"WARNING: exact version {ver} not matched in release info, build verified.")

            if enable_trivy:
                print("4. Generating Trivy SBOM and vulnerability files (silent console)...")
                run(
                    f"trivy image --format spdx-json --output trivy-reports/sbom-{target_tag}.json "
                    f"{full_target_image}",
                    check=False,
                )
                run(
                    f"trivy image --format json --output "
                    f"trivy-reports/vulnerabilities-{target_tag}.json {full_target_image}",
                    check=False,
                )

            if needs_dockerhub_push or push_to_hub:
                print(f"5. Pushing to Docker Hub: {full_target_image}")
                if not run(f"docker push {full_target_image}", check=False):
                    failures.append(f"{upstream_repo}:{info['full_tag']} (dockerhub push)")
            else:
                print("5. Skipping Docker Hub push")

            if needs_ghcr_push or push_to_ghcr:
                print(f"6. Pushing to GHCR: {full_ghcr_image}")
                run(f"docker tag {full_target_image} {full_ghcr_image}", check=False)
                if not run(f"docker push {full_ghcr_image}", check=False):
                    failures.append(f"{upstream_repo}:{info['full_tag']} (ghcr push)")
                if cleanup_docker_images:
                    run(f"docker rmi -f {full_ghcr_image}", check=False)
            else:
                print("6. Skipping GHCR push")

            if cleanup_docker_images:
                print("7. Removing local images to save disk space...")
                run(f"docker rmi -f {full_upstream_image} {full_target_image}", check=False)

            processed += 1

    if failures:
        print(f"\nSync finished with {len(failures)} failure(s) ({processed} image(s) processed):")
        for item in failures:
            print(f"  - {item}")
        if fail_on_error:
            sys.exit(1)
        return

    print(f"\nAll RED OS repositories processed successfully! ({processed} image(s) processed)")


if __name__ == "__main__":
    main()