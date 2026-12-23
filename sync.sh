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
  raw=$(docker manifest inspect --verbose "$src")
  dig=$(jq -sr --arg a "$ARCH" '.[]|select(.Descriptor.platform.architecture==$a)|.Descriptor.digest' <<<"$raw" | head -1)
  [ -n "$dig" ] || { echo "NO $ARCH for $src"; continue; }
  short="${dig#sha256:}"; short="${short:0:12}"
  pin="$tgt-sha$short"
  if docker manifest inspect "$pin" >/dev/null 2>&1; then echo "SKIP $tgt"; continue; fi
  docker pull -q --platform="linux/$ARCH" "$src"
  docker tag "$src" "$tgt"; docker tag "$src" "$pin"
  docker push -q "$pin"; docker push -q "$tgt"
  echo "PUSHED $tgt ($pin)"
done < images.txt
