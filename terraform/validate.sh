#!/bin/sh
# Validate every provider's Terraform exactly as Launchpad assembles it (root + module), with the
# pinned providers. No cloud credentials or state needed (-backend=false).
#
#   docker compose exec worker sh /terraform/validate.sh
#
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

echo "== terraform fmt -check"
terraform fmt -check -recursive -diff "$HERE" || echo "WARNING: formatting differs (run: terraform fmt -recursive terraform/)"

for p in aws azure gcp; do
  echo "== $p"
  d="$WORK/$p"
  mkdir -p "$d/modules/frappe_stack"
  cp "$HERE/roots/$p/"*.tf "$d/"
  cp "$HERE/modules/$p/"*.tf "$d/modules/frappe_stack/"
  terraform -chdir="$d" init -backend=false -input=false -no-color >/dev/null
  terraform -chdir="$d" validate -no-color
done
echo "All Terraform configurations are valid."
