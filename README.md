# RED OS UBI Docker Patch Images

Automated archiving and version-tagging of **RED OS UBI** (Universal Base Image) containers from `registry.red-soft.ru` into **`runalsh/redos-patch`**.

---

## ❓ Problem Statement

The official RED OS registry (`registry.red-soft.ru/ubi8/ubi` and `registry.red-soft.ru/ubi7/ubi`) tags images using weekly build dates (e.g., `8.0.2-260526`, `8.0.2-260714`, `8.0.3-260728`).

### Key Issues:
1. **Upstream Tag Rotation & Purging**: Upstream maintains weekly date tags for current builds. Older build tags for previous patch releases (e.g., `8.0.2`) eventually get deleted or replaced as new minor/patch versions (`8.0.3`) are released.
2. **Missing Fixed Patch Tags**: Upstream does not maintain static, immutable tags like `ubi8-8.0.2` or `ubi8-8.0.3` for historic patch releases.
3. **Reproducibility**: CI/CD pipelines testing against specific RED OS patch releases lose access to target builds once upstream rotates tags.

---

## 🚀 Solution

This repository automates tracking and archiving of RED OS UBI images:
- Automatically scans `registry.red-soft.ru` for available tags on `ubi8/ubi` and `ubi7/ubi`.
- Groups tags by patch version (e.g., `8.0.2`, `8.0.3`, `7.3.6`, `7.3.7`).
- Automatically identifies the **latest/newest build date** for each patch version.
- Pulls the target build, verifies version details in `/etc/os-release` / `/etc/redhat-release`.
- Tags and permanently archives the images under **`runalsh/redos-patch`**:
  - `runalsh/redos-patch:ubi8-8.0.2`
  - `runalsh/redos-patch:ubi8-8.0.3`
  - `runalsh/redos-patch:ubi7-7.3.6`
  - `runalsh/redos-patch:ubi7-7.3.7`

---

## 📦 Docker Hub Repository (`runalsh/redos-patch`)

### RED OS 8 UBI

| Tag | Upstream Source Tag | Description |
|---|---|---|
| `runalsh/redos-patch:ubi8-8.0.2` | `ubi8/ubi:8.0.2-260714` | Final/Latest build of RED OS 8.0.2 |
| `runalsh/redos-patch:ubi8-8.0.3` | `ubi8/ubi:8.0.3-260728` | Latest build of RED OS 8.0.3 |

### RED OS 7 UBI

| Tag | Upstream Source Tag | Description |
|---|---|---|
| `runalsh/redos-patch:ubi7-7.3.6` | `ubi7/ubi:7.3.6-260713` | Final/Latest build of RED OS 7.3.6 |
| `runalsh/redos-patch:ubi7-7.3.7` | `ubi7/ubi:7.3.7-260727` | Latest build of RED OS 7.3.7 |

---

## 🛠 Quick Start

### Pulling from Docker Hub

```bash
docker run --rm -it runalsh/redos-patch:ubi8-8.0.2 cat /etc/redhat-release
docker run --rm -it runalsh/redos-patch:ubi8-8.0.3 cat /etc/redhat-release
docker run --rm -it runalsh/redos-patch:ubi7-7.3.6 cat /etc/redhat-release
docker run --rm -it runalsh/redos-patch:ubi7-7.3.7 cat /etc/redhat-release
```

### Running Sync Locally

```bash
python3 sync.py
```

To test locally without pushing:
```bash
PUSH_TO_DOCKERHUB=false python3 sync.py
```

---

## ⚙️ Repository Structure

```text
.
├── .github/workflows/
│   └── sync.yml        # Daily GitHub Actions workflow (04:00 UTC) to fetch and archive new patch builds
├── sync.py             # Python script for querying registry.red-soft.ru, grouping, verifying, and pushing
└── README.md           # Documentation
```

---

## 🔐 GitHub Actions Secrets

Required secrets in GitHub Secrets:
- `DOCKERHUB_USERNAME`: Your Docker Hub username (`runalsh`)
- `DOCKERHUB_TOKEN`: Personal Access Token Docker Hub
