#!/usr/bin/env bash

set -euo pipefail

gh_wrapper="/home/ubuntu/dbcomp/tools/github/gh"
repository="cheng-wang-ai/dbcomp-seekdb"
included_actions_usd="${INCLUDED_ACTIONS_USD:-12.00}"
required_actions_usd="${REQUIRED_ACTIONS_USD:-2.80}"

permissions="$($gh_wrapper api "repos/$repository/actions/permissions")"
actions_enabled="$(python3 -c 'import json,sys; print(str(json.load(sys.stdin)["enabled"]).lower())' <<< "$permissions")"
echo "actions_enabled=$actions_enabled"
if [[ "$actions_enabled" != "true" ]]; then
  exit 2
fi

if [[ "${BUDGET_HARD_STOP_CONFIRMED:-0}" == "1" ]]; then
  echo "billing_guard=confirmed_product_budget_hard_stop"
  exit 0
fi

if ! billing="$($gh_wrapper api users/cheng-wang-ai/settings/billing/usage \
    -H 'X-GitHub-Api-Version: 2026-03-10' 2>&1)"; then
  if [[ "$billing" == *'needs the "user" scope'* ]]; then
    echo "billing_usage=unavailable_missing_user_scope"
    exit 3
  fi
  echo "billing_usage=unavailable"
  exit 4
fi

python3 -c '
import json, sys
data = json.load(sys.stdin)
items = [item for item in data.get("usageItems", []) if item.get("product") == "Actions"]
gross = sum(float(item.get("grossAmount", 0)) for item in items)
discount = sum(float(item.get("discountAmount", 0)) for item in items)
print(f"actions_gross_amount={gross:.6f}")
print(f"actions_discount_amount={discount:.6f}")
print(f"actions_net_amount={gross - discount:.6f}")
' <<< "$billing"

python3 -c '
import json
import sys

included = float(sys.argv[1])
required = float(sys.argv[2])
data = json.load(sys.stdin)
discount = sum(
    float(item.get("discountAmount", 0))
    for item in data.get("usageItems", [])
    if item.get("product") == "Actions"
)
remaining = max(0.0, included - discount)
print(f"conservative_included_remaining={remaining:.6f}")
print(f"required_for_350_linux_minutes={required:.6f}")
if remaining < required:
    raise SystemExit(5)
' "$included_actions_usd" "$required_actions_usd" <<< "$billing"
