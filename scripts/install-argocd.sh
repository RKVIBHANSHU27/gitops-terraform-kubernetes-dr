#!/usr/bin/env bash
# Install a pinned ArgoCD version on a prepared k3s cluster.
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    echo "Run this script with sudo on the k3s server."
    exit 1
fi

existing=$(k3s kubectl get namespace argocd --ignore-not-found -o name)
if [[ -n "$existing" ]]; then
    echo "The argocd namespace already exists."
    echo "No changes made. Check the existing installation first."
    exit 1
fi

version='v3.5.5'
manifest=$(mktemp)
trap 'rm -f "$manifest"' EXIT

curl --fail --show-error --location --retry 3 \
    "https://raw.githubusercontent.com/argoproj/argo-cd/${version}/manifests/install.yaml" \
    -o "$manifest"

k3s kubectl create namespace argocd
k3s kubectl -n argocd apply --server-side -f "$manifest"

k3s kubectl -n argocd wait \
    --for=condition=Available deployment --all --timeout=300s

k3s kubectl -n argocd rollout status \
    statefulset/argocd-application-controller --timeout=300s

k3s kubectl -n argocd get pods -o wide
echo "ArgoCD ${version} installed and ready."
