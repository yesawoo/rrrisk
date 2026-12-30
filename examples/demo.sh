#!/bin/sh
# Builds an invented shop in a temporary folder, then rates a branch that edits three of its files.
set -eu

# Inside a git hook, variables such as GIT_DIR point at your own repository. Without this, the demo would commit there.
unset $(git rev-parse --local-env-vars)

script=$(cd "$(dirname "$0")/.." && pwd)/rrrisk.py
repo=$(mktemp -d)
trap 'rm -rf "$repo"' EXIT
cd "$repo"

git init -q
git config user.name Demo
git config user.email demo@example.com
git config commit.gpgsign false
git config core.hooksPath /dev/null
mkdir -p docs shop/pages shop/accounts shop/payments

cat > .rrrisk <<'END'
risk: low
why: Docs and tooling. Nothing in this folder is live.
reviewed: 2026-12-30
END
cat > shop/.rrrisk <<'END'
risk: medium
why: Public storefront. A mistake shows, and is quick to fix.
here: high
downtime_cost_per_hour: 250 EUR
reviewed: 2026-12-30
END
cat > shop/accounts/.rrrisk <<'END'
risk: high
why: Names, addresses and order history of real customers.
reviewed: 2026-12-30
END
cat > shop/payments/.rrrisk <<'END'
risk: critical
why: Charges cards. A mistake takes real money.
reviewed: 2026-12-30
END
touch docs/setup.md shop/pages/cart.html shop/accounts/export.py shop/payments/charge.py
git add -A
git commit -qm "The shop"
git tag before

for file in docs/setup.md shop/pages/cart.html shop/accounts/export.py; do
  echo "edited" >> "$file"
done
git commit -qam "Edit three files"

python3 "$script" diff --base before --head HEAD
