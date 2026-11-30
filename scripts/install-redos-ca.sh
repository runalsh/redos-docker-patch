#!/usr/bin/env bash
# Install Russian Trusted Root/Sub CA (Mintsifry) certificates.
#
# registry.red-soft.ru serves a TLS chain signed by the Russian Trusted CA,
# which is absent from stock Ubuntu/Alpine/certifi trust stores. Without it,
# docker pull / python urllib fail with:
#   CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate
#
# Sources (official Gosuslugi portal, gu-st.ru):
#   https://gu-st.ru/content/lending/linux_russian_trusted_root_ca_pem.zip
#   https://gu-st.ru/content/lending/russian_trusted_sub_ca_pem.zip
#
# If gu-st.ru is unreachable, fall back to pinning the chain served by the
# registry itself (issuer of the leaf certificate becomes the trust anchor).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
CERTS_DIR="$(cd "$SCRIPT_DIR/.." && pwd)/certs"
HOST="${REGISTRY_HOST:-registry.red-soft.ru}"
PORT="${REGISTRY_PORT:-443}"
if [[ "$HOST" == *:* ]]; then
    CONNECT="$HOST"
else
    CONNECT="$HOST:$PORT"
fi
BUNDLE="$CERTS_DIR/redos-ca-bundle.pem"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

mkdir -p "$CERTS_DIR" "$TMP_DIR/root" "$TMP_DIR/sub"
command -v openssl >/dev/null 2>&1 || { echo "ERROR: openssl is required"; exit 1; }

fetch() {
    local url="$1" dest="$2"
    if command -v curl >/dev/null 2>&1; then
        curl -fSL --connect-timeout 15 --max-time 90 --retry 3 --retry-delay 2 -o "$dest" "$url"
    else
        wget -q --timeout=30 --tries=3 -O "$dest" "$url"
    fi
}

unzip_quiet() {
    if command -v unzip >/dev/null 2>&1; then
        unzip -o -j "$1" -d "$2" >/dev/null
    else
        python3 - "$1" "$2" <<'PY'
import sys, zipfile
zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])
PY
    fi
}

echo "== Downloading Russian Trusted CA archives (gu-st.ru) =="
if fetch https://gu-st.ru/content/lending/linux_russian_trusted_root_ca_pem.zip "$TMP_DIR/root.zip"; then
    unzip_quiet "$TMP_DIR/root.zip" "$TMP_DIR/root" || echo "WARN: cannot unpack root CA archive"
else
    echo "WARN: cannot download Russian Trusted Root CA archive"
fi
if fetch https://gu-st.ru/content/lending/russian_trusted_sub_ca_pem.zip "$TMP_DIR/sub.zip"; then
    unzip_quiet "$TMP_DIR/sub.zip" "$TMP_DIR/sub" || echo "WARN: cannot unpack sub CA archive"
else
    echo "WARN: cannot download Russian Trusted Sub CA archive"
fi

shopt -s nullglob
: > "$BUNDLE"
for cert in "$TMP_DIR/root"/*.crt "$TMP_DIR/sub"/*.crt; do
    cat "$cert" >> "$BUNDLE"
done
if [ ! -s "$BUNDLE" ]; then
    echo "== Official CA unavailable, pinning chain served by $HOST =="
    rm -f "$TMP_DIR"/chain-*.pem
    openssl s_client -connect "$CONNECT" -servername "${HOST%%:*}" -showcerts </dev/null 2>/dev/null \
        | sed -n '/-----BEGIN CERTIFICATE-----/,/-----END CERTIFICATE-----/p' \
        | awk -v dir="$TMP_DIR" '/-----BEGIN CERTIFICATE-----/{n++} {print > (dir "/chain-" n ".pem")}' || true
    # Prefer the issuer/root of the served chain; fall back to the leaf itself
    # when the server sends no intermediate (leaf pinning, still verifies bytes).
    start=2
    [ -f "$TMP_DIR/chain-2.pem" ] || start=1
    for cert in "$TMP_DIR"/chain-*.pem; do
        idx="${cert##*-}"
        idx="${idx%.pem}"
        if [ "$idx" -ge "$start" ]; then
            cat "$cert" >> "$BUNDLE"
        fi
    done
    if [ ! -s "$BUNDLE" ]; then
        echo "ERROR: could not obtain any CA certificate for $HOST"
        exit 1
    fi
    echo "NOTE: pinned served chain (anchor from cert #$start); set REGISTRY_CA_FILE=$BUNDLE"
fi
shopt -u nullglob

count="$(grep -c 'BEGIN CERTIFICATE' "$BUNDLE" || true)"
chmod 0644 "$BUNDLE"
echo "Wrote $BUNDLE ($count certificate(s))"

if [ "${INSTALL_SYSTEM:-0}" = "1" ] && [ "$(id -u)" = "0" ]; then
    echo "== Installing system-wide CA =="
    mkdir -p /usr/local/share/ca-certificates
    cp "$BUNDLE" /usr/local/share/ca-certificates/redos-ca-bundle.crt
    if command -v update-ca-certificates >/dev/null 2>&1; then
        update-ca-certificates
    elif command -v apk >/dev/null 2>&1; then
        apk add --no-cache ca-certificates
        update-ca-certificates
    else
        echo "WARN: no update-ca-certificates / apk found"
    fi
    echo "System CA store updated."
else
    echo "System-wide install skipped (INSTALL_SYSTEM=1 as root enables it)."
fi

echo "Done."