#!/bin/bash

# Create necessary directories
mkdir -p docs 

# Check if backend directory exists
if [ ! -d "backend" ]; then
    echo "Error: backend directory not found"
    exit 1
fi

echo "Starting Course Materials RAG System..."
echo "Make sure you have set your ANTHROPIC_API_KEY in .env"

# Norton sets SSLKEYLOGFILE to a device path; Python's ssl module then aborts with
# "OPENSSL_Uplink: no OPENSSL_Applink", so the server never starts listening.
unset SSLKEYLOGFILE

# Norton Web Shield re-signs HTTPS traffic with its own root certificate, which certifi
# doesn't trust (model download from huggingface.co fails). Trust it alongside certifi.
NORTON_CERT="/c/ProgramData/Norton/Antivirus/wscert.pem"
if [ -f "$NORTON_CERT" ]; then
    mkdir -p .certs
    uv run python -c "import certifi,sys; sys.stdout.write(open(certifi.where(), encoding='utf-8').read())" > .certs/ca-bundle.pem
    printf '\n' >> .certs/ca-bundle.pem
    cat "$NORTON_CERT" >> .certs/ca-bundle.pem
    CA_BUNDLE="$(cd .certs && pwd -W 2>/dev/null || pwd)/ca-bundle.pem"
    export REQUESTS_CA_BUNDLE="$CA_BUNDLE" SSL_CERT_FILE="$CA_BUNDLE"
fi

# Change to backend directory and start the server
cd backend && uv run uvicorn app:app --reload --port 8000