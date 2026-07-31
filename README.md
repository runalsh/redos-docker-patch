# RED OS UBI Docker Patch Images

Automated archiving and version-tagging of **RED OS UBI** containers (`ubi8/ubi`, `ubi7/ubi`, `redos8c/ubi`, `redos7c/ubi`) from `registry.red-soft.ru` into **`runalsh/redos-patch`**.

---

## ❓ Problem Statement

The official RED OS registry tags images using weekly build dates (e.g., `8.0.2-260526`, `8.0-260728`, `7.3-260727`).

### Key Issues:
1. **Upstream Tag Rotation & Purging**: Upstream maintains weekly date tags for current builds. Older build tags for previous patch releases (e.g., `8.0.2`) eventually get deleted or replaced as new minor/patch versions (`8.0.3`) are released.
2. **Missing Fixed Patch Tags**: Upstream does not maintain static, immutable tags like `ubi8-8.0.2` or `redos8c-8.0` for historic patch releases.
3. **Reproducibility**: CI/CD pipelines testing against specific RED OS patch releases lose access to target builds once upstream rotates tags.

---

## 🚀 Solution

This repository automates tracking and archiving of RED OS UBI images:
- Reads the list of target upstream repositories from **`repositories.json`**.
- Automatically scans `registry.red-soft.ru` for available tags on `ubi8/ubi`, `ubi7/ubi`, `redos8c/ubi`, and `redos7c/ubi`.
- Groups tags by patch version (e.g., `8.0.2`, `8.0.3`, `7.3.6`, `8.0`, `7.3`).
- Automatically identifies the **latest/newest build date** for each patch version.
- Pulls the target build, verifies version details in `/etc/os-release` / `/etc/redhat-release`.
- Tags and permanently archives the images under **`runalsh/redos-patch`**:
  - `runalsh/redos-patch:ubi8-8.0.2`
  - `runalsh/redos-patch:ubi8-8.0.3`
  - `runalsh/redos-patch:ubi7-7.3.6`
  - `runalsh/redos-patch:ubi7-7.3.7`
  - `runalsh/redos-patch:redos8c-8.0`
  - `runalsh/redos-patch:redos7c-7.3`

---

## 📦 Monitored Repositories (`repositories.json`)

The tracked upstream repositories and their target tag prefixes are configured in `repositories.json`:

```json
[
  {
    "upstream": "ubi8/ubi",
    "tag_prefix": "ubi8"
  },
  {
    "upstream": "ubi7/ubi",
    "tag_prefix": "ubi7"
  },
  {
    "upstream": "redos8c/ubi",
    "tag_prefix": "redos8c"
  },
  {
    "upstream": "redos7c/ubi",
    "tag_prefix": "redos7c"
  }
]
```

---

## 🛠 Quick Start

### Pulling from Docker Hub

```bash
docker run --rm -it runalsh/redos-patch:ubi8-8.0.2 cat /etc/redhat-release
docker run --rm -it runalsh/redos-patch:redos8c-8.0 cat /etc/redhat-release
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
├── repositories.json   # Configuration file with upstream repositories to monitor
├── sync.py             # Python script for querying registry.red-soft.ru, grouping, verifying, and pushing
└── README.md           # Documentation
```

---

## 🔐 GitHub Actions Secrets

Required secrets in GitHub Secrets:
- `DOCKERHUB_USERNAME`: Your Docker Hub username (`runalsh`)
- `DOCKERHUB_TOKEN`: Personal Access Token Docker Hub
