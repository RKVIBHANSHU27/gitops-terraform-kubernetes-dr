#!/usr/bin/env bash
# Prepare ArgoCD access to the private GitHub repository.
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    echo "Run with sudo on the k3s server."
    exit 1
fi

if [[ "$#" -gt 1 ]]; then
    echo "Usage: sudo bash prepare-argocd-repo.sh [TOKEN_FILE]"
    exit 1
fi

command -v k3s >/dev/null
command -v python3 >/dev/null
k3s kubectl get namespace argocd >/dev/null

repo_url='https://github.com/RKVIBHANSHU27/gitops-terraform-kubernetes-dr.git'
existing=$(k3s kubectl -n argocd get secret thesis-repo --ignore-not-found -o name)

if [[ -n "$existing" ]]; then
    k3s kubectl -n argocd get secret thesis-repo -o json |
        python3 -c '
import base64
import json
import sys

try:
    secret = json.load(sys.stdin)
    label = secret["metadata"]["labels"]["argocd.argoproj.io/secret-type"]
    data = secret["data"]
    values = {key: base64.b64decode(data[key], validate=True).decode()
              for key in ("type", "url", "username", "password")}
    valid = (label == "repository" and values["type"] == "git"
             and values["url"] == sys.argv[1]
             and values["username"] == "RKVIBHANSHU27" and values["password"])
    if not valid:
        raise ValueError()
except (ValueError, KeyError, TypeError):
    raise SystemExit("Existing thesis-repo settings are unexpected. No changes made.")

print("Existing thesis-repo secret kept.")
' "$repo_url"
    exit 0
fi

token_file=${1:-}
if [[ -z "$token_file" || ! -f "$token_file" || ! -r "$token_file" ]]; then
    echo "Provide a readable file containing the GitHub repository-read token."
    echo "Keep that credential file outside the Git repository."
    exit 1
fi

# Send the Secret directly to Kubernetes without printing the token.
python3 - "$token_file" "$repo_url" <<'PYTHON' | k3s kubectl create -f -
import json
import sys
from pathlib import Path

try:
    token = Path(sys.argv[1]).read_text(encoding="utf-8-sig").strip()
except (OSError, UnicodeError):
    raise SystemExit("Could not read the token file.")

if not token or any(character.isspace() for character in token) or "\0" in token:
    raise SystemExit("The file must contain one non-empty token without whitespace.")

secret = {
    "apiVersion": "v1",
    "kind": "Secret",
    "metadata": {
        "name": "thesis-repo",
        "namespace": "argocd",
        "labels": {"argocd.argoproj.io/secret-type": "repository"}
    },
    "type": "Opaque",
    "stringData": {
        "type": "git",
        "url": sys.argv[2],
        "username": "RKVIBHANSHU27",
        "password": token
    }
}
json.dump(secret, sys.stdout)
PYTHON

echo "ArgoCD repository secret prepared."
