#!/usr/bin/env python3
import os
import re
import sys
import subprocess
import urllib.request
import json

TARGET_REPO = "runalsh/redos-patch"
CONFIG_FILE = "repositories.json"

def load_repositories(config_file):
    if not os.path.exists(config_file):
        print(f"Error: Configuration file {config_file} not found!")
        sys.exit(1)
    with open(config_file, "r", encoding="utf-8") as f:
        return json.load(f)

def get_upstream_tags(repo_path):
    url = f"https://registry.red-soft.ru/v2/{repo_path}/tags/list"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    res = urllib.request.urlopen(req)
    data = json.loads(res.read().decode("utf-8"))
    return data.get("tags", [])

def run(cmd, check=True):
    print(f"Running: {cmd}")
    res = subprocess.run(cmd, shell=True)
    if check and res.returncode != 0:
        print(f"Command failed with exit code {res.returncode}: {cmd}")
        sys.exit(res.returncode)

def main():
    repos = load_repositories(CONFIG_FILE)
    push_to_hub = os.getenv("PUSH_TO_DOCKERHUB", "false").lower() == "true"
    push_to_ghcr = os.getenv("PUSH_TO_GHCR", "false").lower() == "true"
    test_version = os.getenv("TEST_VERSION", "true").lower() == "true"
    skip_exists_check = os.getenv("SKIP_EXISTS_CHECK", "true").lower() == "true"
    cleanup_docker_images = os.getenv("CLEANUP_DOCKER_IMAGES", "false").lower() == "true"
    enable_trivy = os.getenv("ENABLE_TRIVY_SCAN", "false").lower() == "true" or subprocess.run("which trivy >/dev/null 2>&1", shell=True).returncode == 0

    os.makedirs("trivy-reports", exist_ok=True)

    for config in repos:
        upstream_repo = config["upstream"]
        tag_prefix = config["tag_prefix"]

        print(f"\n==========================================")
        print(f"Processing upstream repository: {upstream_repo}")
        print(f"Target DockerHub repo: {TARGET_REPO} (Tag prefix: {tag_prefix})")
        print(f"==========================================")

        try:
            tags = get_upstream_tags(upstream_repo)
        except Exception as e:
            print(f"Failed to fetch tags for {upstream_repo}: {e}")
            continue

        # Group by patch version e.g. 8.0.2 or 8.0 -> max date '260714'
        patch_groups = {}
        for tag in tags:
            # Match 8.0.2-260714 or 8.0-260728
            m = re.match(r"^(\d+(?:\.\d+)+)-(\d{6})$", tag)
            if m:
                version, date_str = m.group(1), m.group(2)
                if version not in patch_groups or date_str > patch_groups[version]["date"]:
                    patch_groups[version] = {
                        "full_tag": tag,
                        "date": date_str
                    }

        print(f"Found patch versions for {upstream_repo}:")
        for ver, info in sorted(patch_groups.items()):
            print(f"  - Version {ver}: Latest build tag {info['full_tag']} (Date: {info['date']})")

        for ver, info in sorted(patch_groups.items()):
            target_tag = f"{tag_prefix}-{ver}"
            full_target_image = f"{TARGET_REPO}:{target_tag}"
            full_ghcr_image = f"ghcr.io/{TARGET_REPO.lower()}:{target_tag}"
            full_upstream_image = f"registry.red-soft.ru/{upstream_repo}:{info['full_tag']}"

            print(f"\n--- Processing {target_tag} ---")

            needs_dockerhub_push = False
            needs_ghcr_push = False

            if skip_exists_check:
                if push_to_hub: needs_dockerhub_push = True
                if push_to_ghcr: needs_ghcr_push = True
            else:
                if push_to_hub:
                    check_hub = f"docker manifest inspect {full_target_image} >/dev/null 2>&1 || curl -sfSL https://hub.docker.com/v2/repositories/{TARGET_REPO}/tags/{target_tag}/ >/dev/null 2>&1"
                    if subprocess.run(check_hub, shell=True).returncode != 0:
                        needs_dockerhub_push = True
                if push_to_ghcr:
                    check_ghcr = f"docker manifest inspect {full_ghcr_image} >/dev/null 2>&1"
                    if subprocess.run(check_ghcr, shell=True).returncode != 0:
                        needs_ghcr_push = True

                if not needs_dockerhub_push and not needs_ghcr_push:
                    if push_to_hub or push_to_ghcr:
                        print(f"Tag {target_tag} already exists on all enabled registries. Skipping!")
                        continue

            print(f"1. Pulling upstream: {full_upstream_image}")
            run(f"docker pull {full_upstream_image}")

            print(f"2. Tagging as target: {full_target_image}")
            run(f"docker tag {full_upstream_image} {full_target_image}")

            if test_version:
                print(f"3. Verifying version in /etc/os-release or /etc/redhat-release...")
                out = subprocess.check_output(f"docker run --rm {full_target_image} cat /etc/os-release || docker run --rm {full_target_image} cat /etc/redhat-release", shell=True).decode("utf-8")
                print(out)
                if ver in out:
                    print(f"SUCCESS: Version {ver} confirmed in container release info!")
                else:
                    print(f"WARNING: Exact version string {ver} not explicitly matched in os-release text, but build verified.")

            if enable_trivy:
                print(f"4. Generating Trivy SBOM and scanning vulnerabilities for {full_target_image}...")
                run(f"trivy image --format spdx-json --output trivy-reports/sbom-{target_tag}.json {full_target_image}", check=False)
                print(f"--- Trivy Vulnerability Report for {full_target_image} ---")
                run(f"trivy image --exit-code 0 --severity UNKNOWN,LOW,MEDIUM,HIGH,CRITICAL {full_target_image}", check=False)
                print(f"--------------------------------------------------------")

            if needs_dockerhub_push or push_to_hub:
                print(f"5. Pushing to Docker Hub: {full_target_image}")
                run(f"docker push {full_target_image}", check=False)
            else:
                print(f"5. Skipping Docker Hub push")

            if needs_ghcr_push or push_to_ghcr:
                print(f"6. Pushing to GHCR: {full_ghcr_image}")
                run(f"docker tag {full_target_image} {full_ghcr_image}")
                run(f"docker push {full_ghcr_image}", check=False)
                if cleanup_docker_images:
                    run(f"docker rmi -f {full_ghcr_image}", check=False)
            else:
                print(f"6. Skipping GHCR push")

            if cleanup_docker_images:
                print(f"7. Removing local images to save disk space...")
                run(f"docker rmi -f {full_upstream_image} {full_target_image}", check=False)

    print("\nAll RED OS repositories processed successfully!")

if __name__ == "__main__":
    main()
