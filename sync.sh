#!/usr/bin/env bash
set -euo pipefail
REG="${SWR_REGISTRY:-swr.cn-east-3.myhuaweicloud.com}"
ORG="${SWR_ORG:-ymjake}"
ARCH="${SYNC_ARCH:-amd64}"
echo "$SWR_PASSWORD" | docker login "$REG" -u "$SWR_USERNAME" --password-stdin
while read -r src name; do
  [[ -z "$src" || "$src" == \#* ]] && continue
  name="${name:-${src##*/}}"; name="${name%%:*}"
  tag="${src##*:}"; tgt="$REG/$ORG/$name:$tag"
  m=$(docker manifest inspect "$src")
  dig=$(jq -r --arg a "$ARCH" '.manifests[]?|select(.platform.architecture==$a and .platform.os=="linux")|.digest' <<<"$m" | head -1)
  [ -n "$dig" ] || dig="sha256:$(sha256sum <<<"$m" | cut -c1-64)"
  pin="$tgt-sha${dig#sha256:}"; pin="${pin:0:${#pin}}"
  pin="${tgt}-sha${dig:7:12}"
  if docker manifest inspect "$pin" >/dev/null 2>&1; then echo "SKIP $tgt"; continue; fi
  docker pull -q --platform="linux/$ARCH" "$src"
  docker tag "$src" "$tgt"; docker tag "$src" "$pin"
  docker push -q "$pin"; docker push -q "$tgt"
  echo "PUSHED $tgt ($pin)"
done < images.txt
