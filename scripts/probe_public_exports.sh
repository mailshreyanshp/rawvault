#!/usr/bin/env bash
set -euo pipefail

while read -r feed url; do
  status=$(curl --proto '=https' --silent --show-error --max-time 20 \
    --head -A 'rawvault/0.1 (public-record archival crawler)' \
    --output /dev/null --write-out '%{http_code}' "$url") || status=000
  printf '%s HEAD %s %s\n' "$feed" "$status" "$url"
done <<'EXPORTS'
ca_abc_liquor https://www.abc.ca.gov/wp-content/uploads/DailyExport-CSV.zip
usda_fsis_mpi https://www.fsis.usda.gov/fsis/api/establishments/mpi
sf_biz_locations https://data.sf.gov/api/v3/views/g8m3-pdis/export.csv
denver_biz_lic https://data.colorado.gov/api/v3/views/s9wt-dsfz/export.csv
EXPORTS
