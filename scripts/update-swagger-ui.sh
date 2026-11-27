#!/usr/bin/env bash
# Refresh the self-hosted Swagger UI in mise/static/swagger-ui from npm.
# Usage: scripts/update-swagger-ui.sh 5.35.0
set -euo pipefail
version="${1:?usage: $0 <swagger-ui-dist version>}"
dest="$(cd "$(dirname "$0")/.." && pwd)/mise/static/swagger-ui"
url="https://registry.npmjs.org/swagger-ui-dist/-/swagger-ui-dist-${version}.tgz"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl -fsSL "$url" | tar xz -C "$tmp"
for f in swagger-ui-bundle.js swagger-ui-bundle.js.LICENSE.txt swagger-ui.css LICENSE NOTICE favicon-32x32.png; do
  cp "$tmp/package/$f" "$dest/$f"
done
# Drop source map links; the maps aren't shipped.
sed -i.bak '/sourceMappingURL=/d' "$dest/swagger-ui.css" "$dest/swagger-ui-bundle.js" && rm -f "$dest"/*.bak
echo "swagger-ui-dist ${version} from ${url}. Update with scripts/update-swagger-ui.sh <version>." > "$dest/VERSION"
echo "Swagger UI ${version} is in ${dest}"
