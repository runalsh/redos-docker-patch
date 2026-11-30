#!/usr/bin/env bash
# Install the Russian Trusted Root/Sub CA (Mintsifry) for registry.red-soft.ru.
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
# If gu-st.ru is unreachable (403 from non-RU networks), the chain served by
# the registry itself is pinned: TLS verification stays on, the certificate
# bytes are pinned instead of chaining to a public root.
#
# Env:
#   REGISTRY_HOST=registry.red-soft.ru  upstream registry (host or host:port)
#   REGISTRY_PORT=443                   used only when REGISTRY_HOST has no port
#   INSTALL_SYSTEM=1                    install CA system-wide (default: on when root)
#   SKIP_SYSTEM_INSTALL=1               never touch the system trust store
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
ROOT_ZIP_URL="${CA_ROOT_ZIP_URL:-https://gu-st.ru/content/lending/linux_russian_trusted_root_ca_pem.zip}"
SUB_ZIP_URL="${CA_SUB_ZIP_URL:-https://gu-st.ru/content/lending/russian_trusted_sub_ca_pem.zip}"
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

# Is the certificate loadable by python ssl (RSA/ECDSA)? GOST certs are not.
cert_usable() {
    local pem="$1"
    [ -s "$pem" ] || return 1
    if command -v python3 >/dev/null 2>&1; then
        python3 - "$pem" <<'PY' >/dev/null 2>&1
import ssl, sys
ssl.create_default_context().load_verify_locations(cafile=sys.argv[1])
PY
        return $?
    fi
    openssl x509 -in "$pem" -noout >/dev/null 2>&1
}

# Append a single certificate as PEM; convert DER, skip GOST/unsupported ones.
append_cert() {
    local file="$1" pem="$TMP_DIR/single.pem"
    rm -f "$pem"
    if grep -q -- '-----BEGIN CERTIFICATE-----' "$file" 2>/dev/null; then
        cp "$file" "$pem"
    elif openssl x509 -inform DER -in "$file" -out "$pem" 2>/dev/null; then
        echo "NOTE: converted DER certificate to PEM: $file"
    else
        echo "WARN: skipped file without a certificate: $file"
        return 1
    fi
    if cert_usable "$pem"; then
        cat "$pem" >> "$BUNDLE"
        return 0
    fi
    echo "WARN: certificate unusable by python/openssl (GOST?) - skipped: $file"
    return 1
}

echo "== Downloading Russian Trusted CA archives (gu-st.ru) =="
if fetch "$ROOT_ZIP_URL" "$TMP_DIR/root.zip"; then
    unzip_quiet "$TMP_DIR/root.zip" "$TMP_DIR/root" || echo "WARN: cannot unpack root CA archive"
else
    echo "WARN: cannot download Russian Trusted Root CA archive"
fi
if fetch "$SUB_ZIP_URL" "$TMP_DIR/sub.zip"; then
    unzip_quiet "$TMP_DIR/sub.zip" "$TMP_DIR/sub" || echo "WARN: cannot unpack sub CA archive"
else
    echo "WARN: cannot download Russian Trusted Sub CA archive"
fi

shopt -s nullglob
: > "$BUNDLE"
for cert in "$TMP_DIR/root"/*.crt "$TMP_DIR/root"/*.pem "$TMP_DIR/sub"/*.crt "$TMP_DIR/sub"/*.pem; do
    append_cert "$cert" || true
done

if ! grep -q -- '-----BEGIN CERTIFICATE-----' "$BUNDLE"; then
    echo "== Official CA unavailable, pinning chain served by $HOST =="
    rm -f "$TMP_DIR"/chain-*.pem
    openssl s_client -connect "$CONNECT" -servername "${HOST%%:*}" -showcerts </dev/null 2>/dev/null \
        | sed -n '/-----BEGIN CERTIFICATE-----/,/-----END CERTIFICATE-----/p' \
        | awk -v dir="$TMP_DIR" '/-----BEGIN CERTIFICATE-----/{n++} {print > (dir "/chain-" n ".pem")}' || true
    for cert in "$TMP_DIR"/chain-*.pem; do
        append_cert "$cert" || true
    done
    if ! grep -q -- '-----BEGIN CERTIFICATE-----' "$BUNDLE"; then
        echo "ERROR: could not obtain any certificate for $HOST"
        exit 1
    fi
    echo "NOTE: pinned served chain (TLS verification stays on, bytes pinned)."
fi
shopt -u nullglob

# Hard gate: Python's ssl must be able to load what we just wrote.
if command -v python3 >/dev/null 2>&1; then
    if ! python3 - "$BUNDLE" <<'PY'
import ssl, sys
ctx = ssl.create_default_context()
ctx.load_verify_locations(cafile=sys.argv[1])
PY
    then
        echo "ERROR: $BUNDLE is not a loadable PEM bundle"
        exit 1
    fi
    echo "PEM bundle validated by python ssl."
fi

count="$(grep -c -- '-----BEGIN CERTIFICATE-----' "$BUNDLE" || true)"
chmod 0644 "$BUNDLE"
echo "Wrote $BUNDLE ($count certificate(s))"

install_system=0
if [ "${SKIP_SYSTEM_INSTALL:-0}" = "1" ]; then
    install_system=0
elif [ "${INSTALL_SYSTEM:-0}" = "1" ] || [ "$(id -u)" = "0" ]; then
    install_system=1
fi

if [ "$install_system" = "1" ] && [ "$(id -u)" = "0" ]; then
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
    echo "System-wide install skipped (run as root, or INSTALL_SYSTEM=1)."
fi

echo "Done."