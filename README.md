# RED OS Docker Patch Images

Automated sync and tag mapping for RED OS patch releases from `registry.red-soft.ru` into **`runalsh/redos-patch`**.

---

## ❓ Problem Statement

RED OS distributes image updates on their official registry (`registry.red-soft.ru`).

This project automatically tracks upstream patch builds and maps them into clear Docker Hub tags for easy deployment.

---

## 📦 Tracked Repositories and Tag Mappings

| Upstream Repository | Docker Hub Tag Prefix | Example Tag |
|---|---|---|
| `ubi8/ubi` | `8` | `runalsh/redos-patch:8-8.0.2` |
| `ubi7/ubi` | `7` | `runalsh/redos-patch:7-7.3.4` |
| `redos8c/ubi` | `8c` | `runalsh/redos-patch:8c-8.0` |
| `redos7c/ubi` | `7c` | `runalsh/redos-patch:7c-7.3` |

---

## 🛠 Quick Start

### Using pre-built images from Docker Hub

```bash
docker run --rm -it runalsh/redos-patch:8-8.0.2 cat /etc/os-release
docker run --rm -it runalsh/redos-patch:7-7.3.4 cat /etc/os-release
```

### Local Sync

To run the sync script locally:

```bash
python3 sync.py
```

---

## 🔧 Environment Variables

The `sync.py` script supports the following configuration environment variables:

| Variable | Default | Description |
|---|---|---|
| `TEST_VERSION` | `true` | When set to `true`, verifies container functionality and validates `/etc/os-release` or `/etc/redhat-release`. |
| `PUSH_TO_DOCKERHUB` | `false` | When set to `true`, automatically pushes synced images to Docker Hub (`runalsh/redos-patch:<tag>`). |
| `CLEANUP_DOCKER_IMAGES` | `false` | When set to `true`, deletes local Docker images (`docker rmi`) after sync to conserve disk space. |
| `SKIP_EXISTS_CHECK` | `false` | When set to `false`, checks if the image tag already exists on Docker Hub and skips sync if present. Set to `true` to force syncing all tags regardless of Docker Hub status. |
| `ENABLE_TRIVY_SCAN` | `false` | When set to `true` (or when `trivy` binary is present), generates SPDX SBOM reports (`trivy-reports/sbom-<tag>.json`) and logs vulnerabilities to stdout without failing the sync pipeline (`--exit-code 0`). |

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
│   └── sync.yml            # Automated CI pipeline for syncing, testing, scanning, and pushing to Docker Hub
├── sync.py                  # Sync script for fetching tags, scanning via Trivy, verifying, and pushing
├── repositories.json        # Tracked upstream repositories configuration
└── README.md                # Project documentation
```

---

## 🔐 GitHub Actions Secrets

The CI workflow requires the following secrets in GitHub Secrets:
- `DOCKERHUB_USERNAME`: Your Docker Hub username (`runalsh`)
- `DOCKERHUB_TOKEN`: Docker Hub Personal Access Token
