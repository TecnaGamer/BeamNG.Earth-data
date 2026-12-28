#!/usr/bin/env bash
# The FCC station pack for the site job of rail.yml: site/radio-fcc, the pack built last among this repo's last artifacts
# radio-fcc (radio-fcc.yml, main branch only) and the one the Pages site serves now. A deploy replaces the whole site,
# so without the latter a week without a good artifact would take the pack off Pages. Every pack is held against the
# reader's rules first (tools/build_fcc_radio.py pick); when none passes there is no site/radio-fcc. Always exits 0: the
# rest of the site publishes either way.
# Needs gh with GH_TOKEN, and GITHUB_REPOSITORY; run in the checkout's root. RADIO_FCC_LIVE: another address of the
# live pack (the tests).
set -uo pipefail
TOOL="$(dirname "${BASH_SOURCE[0]}")/build_fcc_radio.py"
PARTS=parts/radio-fcc
rm -rf "$PARTS"; mkdir -p "$PARTS"
packs=()
ids=$(timeout 60 gh api "repos/$GITHUB_REPOSITORY/actions/artifacts?name=radio-fcc&per_page=20" -q '[.artifacts[] | select((.expired | not) and .workflow_run.head_branch == "main" and .workflow_run.head_repository_id == .workflow_run.repository_id)][:5][].workflow_run.id') || ids=
for id in $ids; do
  if timeout 120 gh run download "$id" -R "$GITHUB_REPOSITORY" -n radio-fcc -D "$PARTS/$id"; then packs+=("$PARTS/$id"); fi
done
if timeout 300 python3 -I "$TOOL" live "$PARTS/live" ${RADIO_FCC_LIVE:+--url "$RADIO_FCC_LIVE"}; then packs+=("$PARTS/live"); fi
if [ ${#packs[@]} -eq 0 ] || ! python3 -I "$TOOL" pick site/radio-fcc "${packs[@]}"; then
  rm -rf site/radio-fcc
  echo "::warning::radio-fcc: no pack passes its check, not published this run"
fi
exit 0
