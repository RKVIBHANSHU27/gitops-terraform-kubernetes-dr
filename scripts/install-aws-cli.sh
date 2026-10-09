#!/usr/bin/env bash
# Install AWS CLI on the Ubuntu server.
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    echo "Run this script with sudo."
    exit 1
fi

version="2.37.9"

# Keep an existing installation if its version matches.
if command -v aws >/dev/null 2>&1; then
    installed=$(aws --version 2>&1)
    if [[ "$installed" == "aws-cli/$version "* ]]; then
        echo "AWS CLI $version is already installed."
        exit 0
    fi
    echo "A different AWS CLI version exists. No changes made."
    exit 1
fi

# Install the tools needed to download and extract AWS CLI.
apt-get update
apt-get install -y ca-certificates curl unzip

temporary=$(mktemp -d)
trap 'rm -rf "$temporary"' EXIT

curl --fail --show-error --location --retry 3 \
    "https://awscli.amazonaws.com/awscli-exe-linux-x86_64-${version}.zip" \
    -o "$temporary/aws.zip"

unzip -q "$temporary/aws.zip" -d "$temporary"
"$temporary/aws/install"

/usr/local/bin/aws --version
