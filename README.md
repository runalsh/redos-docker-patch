# RED OS Docker Patch Images

Automated sync and tag mapping for RED OS patch releases from `registry.red-soft.ru` into **`runalsh/redos-patch`** and **`ghcr.io/runalsh/redos-patch`**.

---

## ❓ Problem Statement

RED OS distributes image updates on their official registry (`registry.red-soft.ru`).

This project automatically tracks upstream patch builds and maps them into clear Docker Hub & GHCR tags for easy deployment.

---

## 🔐 TLS trust for `registry.red-soft.ru`

`registry.red-soft.ru` serves a certificate chain signed by the **Russian Trusted Root / Sub CA** (Mintsifry). That CA is absent from stock trust stores (Ubuntu, Alpine, Python `certifi`), so plain `urllib` / `docker pull` fail with:

```text
CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate (_ssl.c:1147)
```

Fix: `scripts/install-redos-ca.sh`

- downloads the official CA archives from the Gosuslugi portal (`gu-st.ru`);
- writes a PEM bundle to `certs/redos-ca-bundle.pem` (loaded by `sync.py` via `REGISTRY_CA_FILE`);
- validates every certificate with Python `ssl` and skips **GOST 2025** certs — OpenSSL/Python/Go cannot use them, and one such block makes the whole bundle unloadable (`[X509] PEM lib`);
- with `INSTALL_SYSTEM=1` (default when run as root) installs the bundle into the system trust store and runs `update-ca-certificates`, so `dockerd` and `curl` trust the registry too.

If `gu-st.ru` is unreachable (geo-blocking, outages), the script pins the chain served by the registry itself, so the sync still proceeds with a verified pinned anchor. `sync.py` does the same automatically if the bundle turns out empty/unloadable: it re-pins the served chain and retries.

```bash
# CI / root shell: system-wide install happens automatically when run as root
sudo bash scripts/install-redos-ca.sh
sudo systemctl restart docker  # dockerd caches the system CA pool per process

# local run without root
bash scripts/install-redos-ca.sh
export REGISTRY_CA_FILE=./certs/redos-ca-bundle.pem
```

---

## CI (GitHub Actions)

`gu-st.ru` archives ship **GOST 2025** certs. OpenSSL/Python/Go cannot load them, so importing the official bundle on CI is a dead end. The registry is declared insecure instead, as the very first step:

- `{"insecure-registries": ["registry.red-soft.ru"]}` merged into `/etc/docker/daemon.json`;
- `"features": {"containerd-snapshotter": false}` forces the classic image store — dockerd 28 pulls through containerd, which ignores `insecure-registries` (this is why pulls kept failing with `x509` while `docker info` already listed the host);
- config is backed up and restored automatically if dockerd refuses to start;
- `sync.py` runs with `REGISTRY_INSECURE_TLS=true` (GitHub Python ships its own CA bundle);
- **skopeo fallback**: if a `docker pull` still fails on TLS, `sync.py` retries with `skopeo copy --src-tls-verify=false docker://… docker-daemon:…`, bypassing dockerd's TLS stack.

Runner-local: the daemon config lives only for the job, and it disables certificate verification for `registry.red-soft.ru` on that runner.

```bash
# local run with a verified pinned chain instead
bash scripts/install-redos-ca.sh
export REGISTRY_CA_FILE=./certs/redos-ca-bundle.pem
```

`REGISTRY_INSECURE_TLS=true` disables certificate verification entirely and prints a loud warning. Prefer the pinned chain for local runs.

## 📦 Available Images and Registries

| Upstream Repository | Tag Prefix | Docker Hub Image Link | GHCR Package Link |
|---|---|---|---|
| `ubi8/ubi` | `8` | [`runalsh/redos-patch:8-<version>`](https://hub.docker.com/r/runalsh/redos-patch/tags) | [`ghcr.io/runalsh/redos-patch:8-<version>`](https://github.com/users/runalsh/packages/container/package/redos-patch) |
| `ubi7/ubi` | `7` | [`runalsh/redos-patch:7-<version>`](https://hub.docker.com/r/runalsh/redos-patch/tags) | [`ghcr.io/runalsh/redos-patch:7-<version>`](https://github.com/users/runalsh/packages/container/package/redos-patch) |
| `redos8c/ubi` | `8c` | [`runalsh/redos-patch:8c-<version>`](https://hub.docker.com/r/runalsh/redos-patch/tags) | [`ghcr.io/runalsh/redos-patch:8c-<version>`](https://github.com/users/runalsh/packages/container/package/redos-patch) |
| `redos7c/ubi` | `7c` | [`runalsh/redos-patch:7c-<version>`](https://hub.docker.com/r/runalsh/redos-patch/tags) | [`ghcr.io/runalsh/redos-patch:7c-<version>`](https://github.com/users/runalsh/packages/container/package/redos-patch) |

---

## 🛠 Quick Start

### Docker Hub

```bash
docker run --rm -it runalsh/redos-patch:8-8.0.2 cat /etc/os-release
docker run --rm -it runalsh/redos-patch:7-7.3.4 cat /etc/os-release
```

### GitHub Container Registry (GHCR)

```bash
docker run --rm -it ghcr.io/runalsh/redos-patch:8-8.0.2 cat /etc/os-release
docker run --rm -it ghcr.io/runalsh/redos-patch:7-7.3.4 cat /etc/os-release
```

### Local Sync

To run the sync script locally:

```bash
bash scripts/install-redos-ca.sh
export REGISTRY_CA_FILE=./certs/redos-ca-bundle.pem
python3 sync.py
```

Run the regression tests (TLS trust, registry auth, tag pagination, patch grouping):

```bash
python3 tests/test_sync_tls.py
```

---

## 🔧 Environment Variables

The `sync.py` script supports the following configuration environment variables:

| Variable | Default | Description |
|---|---|---|
| `TEST_VERSION` | `true` | When set to `true`, verifies container functionality and validates `/etc/os-release` or `/etc/redhat-release`. |
| `PUSH_TO_DOCKERHUB` | `false` | When set to `true`, automatically pushes synced images to Docker Hub (`runalsh/redos-patch:<tag>`). |
| `PUSH_TO_GHCR` | `false` | When set to `true`, automatically pushes synced images to GitHub Packages / GHCR (`ghcr.io/runalsh/redos-patch:<tag>`). |
| `CLEANUP_DOCKER_IMAGES` | `false` | When set to `true`, deletes local Docker images (`docker rmi`) after sync to conserve disk space. |
| `SKIP_EXISTS_CHECK` | `true` | When set to `true`, forces syncing all tags regardless of remote registry status. Set to `false` to enable checking and skipping existing tags. |
| `ENABLE_TRIVY_SCAN` | `false` | When set to `true` (or when `trivy` binary is present), generates SPDX SBOM reports (`trivy-reports/sbom-<tag>.json`) and logs vulnerabilities to stdout without failing the sync pipeline (`--exit-code 0`). |
| `REGISTRY_HOST` | `registry.red-soft.ru` | Upstream registry host, `host:port` accepted. |
| `REGISTRY_CA_FILE` | unset | Extra CA bundle(s) to trust; comma or path-separator separated. `./certs/*.pem` is loaded automatically. |
| `REGISTRY_INSECURE_TLS` | `false` (CI: `true`) | Disables TLS verification for the upstream registry (prints a warning). Required on GitHub Actions because the GOST chain is unloadable. |
| `REGISTRY_CA_PIN` | `true` | If trust fails, pin the certificate chain served by the registry (verification stays on, bytes pinned). |
| `REGISTRY_CA_BUNDLE` | `certs/redos-ca-bundle.pem` | Path where the pinned bundle is written by `sync.py`. |
| `REGISTRY_USERNAME` / `REGISTRY_PASSWORD` | unset | Only needed if the upstream registry requires authentication. |
| `FAIL_ON_ERROR` | `true` | Exit non-zero and list every failed repo/tag instead of reporting success after partial failure. |
| `HTTP_RETRIES` / `HTTP_TIMEOUT` | `3` / `30` | Retry count and per-request timeout (seconds) for registry API calls. |
| `TARGET_REPO` | `runalsh/redos-patch` | Target Docker Hub / GHCR repository. |

---

## 🛡 Security & Trivy Scanning

During sync execution, images are scanned using [Trivy](https://github.com/aquasecurity/trivy):
- **SBOM Generation**: Exported in SPDX-JSON format (`trivy-reports/sbom-<tag>.json`) and saved to GitHub Actions Job Artifacts (`redos-sbom-reports`).
- **Vulnerability Logging**: Vulnerabilities (UNKNOWN, LOW, MEDIUM, HIGH, CRITICAL) are logged to build stdout. Scans execute with `--exit-code 0`, ensuring pipeline continuity regardless of identified CVEs.

---

## ⚙️ Repository Structure

```text
.
├── .github/workflows/
│   └── sync.yml            # Automated CI: insecure-registries + sync, test, scan, push
├── certs/                  # Generated CA bundle (gitignored)
├── scripts/
│   └── install-redos-ca.sh # Installs Russian Trusted CA / pins served chain
├── tests/
│   └── test_sync_tls.py    # TLS trust, token auth, pagination, grouping tests
├── sync.py                  # Sync script for fetching tags, scanning via Trivy, verifying, and pushing
├── repositories.json        # Tracked upstream repositories configuration
└── README.md                # Project documentation
```

---

## 🔐 GitHub Actions Secrets

The CI workflow requires the following secrets in GitHub Secrets:
- `DOCKERHUB_USERNAME`: Your Docker Hub username (`runalsh`)
- `DOCKERHUB_TOKEN`: Docker Hub Personal Access Token
- `${{ secrets.GITHUB_TOKEN }}`: Automatically provided by GitHub for GHCR publishing
- `REDOS_REGISTRY_USERNAME` / `REDOS_REGISTRY_PASSWORD` (optional): only if `registry.red-soft.ru` requires authentication
