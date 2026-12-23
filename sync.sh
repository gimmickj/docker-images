#!/usr/bin/env bash
# 纯 bash + Docker CLI 镜像同步（参考 xuxiaowei-com-cn/docker-images）
# 读取 images.txt：<上游镜像:tag>  <SWR 目标仓库名>
# 依赖：docker、jq（GitHub Actions ubuntu-latest 自带）
set -euo pipefail

REGISTRY="${SWR_REGISTRY:-swr.cn-east-3.myhuaweicloud.com}"
ORG="${SWR_ORG:-ymjake}"
SYNC_ARCH="${SYNC_ARCH:-amd64}"          # amd64 / arm64 / all
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIST="$ROOT/images.txt"

log() { echo "[$(date -u +%H:%M:%S)] $*"; }

echo "${SWR_PASSWORD}" | docker login "$REGISTRY" --username "${SWR_USERNAME}" --password-stdin >/dev/null
log "logged in to $REGISTRY"

while read -r line; do
  line="${line%%#*}"
  read -r SRC NAME _ <<<"$line" || true
  [ -z "${SRC:-}" ] && continue
  [ -z "${NAME:-}" ] && NAME="${SRC##*/}"
  NAME="${NAME%%:*}"
  TAG="${SRC##*:}"
  [ -n "$TAG" ] || TAG="latest"
  TARGET="$REGISTRY/$ORG/$NAME:$TAG"

  log "=== $SRC -> $TARGET ==="

  # 读取上游描述信息（多架构索引或单架构）
  if ! RAW="$(docker manifest inspect --verbose "$SRC" 2>&1)"; then
    log "ERROR cannot inspect $SRC: $RAW"
    continue
  fi

  mapfile -t ARCHS < <(printf '%s\n' "$RAW" | jq -s -r '
    .[] | select(.Descriptor.platform.architecture != "unknown" and .Descriptor.platform.os == "linux")
    | .Descriptor.platform.architecture' | sort -u)

  if [ "${#ARCHS[@]}" -eq 0 ]; then
    log "ERROR no linux architecture found"
    continue
  fi

  if [ "$SYNC_ARCH" != "all" ]; then
    FOUND=0
    for a in "${ARCHS[@]}"; do [ "$a" = "$SYNC_ARCH" ] && FOUND=1; done
    if [ "$FOUND" -eq 0 ]; then
      log "SKIP arch $SYNC_ARCH not in [${ARCHS[*]}]"
      continue
    fi
    ARCHS=("$SYNC_ARCH")
  fi
  log "architectures: ${ARCHS[*]}"

  # 为选中的架构取上游单架构 manifest digest，生成不可变 pin tag
  LOCAL_TAGS=()
  SKIP_ALL=1
  for ARCH in "${ARCHS[@]}"; do
    DIGEST="$(printf '%s\n' "$RAW" | jq -s -r --arg a "$ARCH" '
      .[] | select(.Descriptor.platform.architecture == $a and .Descriptor.platform.os == "linux")
      | .Descriptor.digest' | head -n1)"
    if [ -z "$DIGEST" ] || [ "$DIGEST" = "null" ]; then
      log "ERROR no digest for $ARCH"
      continue
    fi
    SHORT="${DIGEST#sha256:}"
    SHORT="${SHORT:0:12}"
    PIN="$REGISTRY/$ORG/$NAME:$TAG-sha$SHORT"

    if docker manifest inspect "$PIN" >/dev/null 2>&1; then
      log "SKIP unchanged ($PIN exists)"
      continue
    fi
    SKIP_ALL=0

    log "pull --platform=linux/$ARCH $SRC"
    docker pull --quiet --platform="linux/$ARCH" "$SRC"

    if [ "$SYNC_ARCH" = "all" ]; then
      ARCH_TAG="$TARGET-$ARCH"
      docker tag "$SRC" "$ARCH_TAG"
      docker push --quiet "$ARCH_TAG"
      LOCAL_TAGS+=("$ARCH_TAG")
    else
      docker tag "$SRC" "$TARGET"
    fi

    docker tag "$SRC" "$PIN"
    docker push --quiet "$PIN"
    log "pushed $PIN"
  done

  if [ "$SKIP_ALL" -eq 1 ]; then
    continue
  fi

  if [ "$SYNC_ARCH" = "all" ]; then
    docker manifest create "$TARGET" "${LOCAL_TAGS[@]}" --amend
    docker manifest push "$TARGET"
    log "merged multi-arch manifest $TARGET (${LOCAL_TAGS[*]})"
  else
    docker push --quiet "$TARGET"
    log "pushed $TARGET"
  fi
done < "$LIST"

log "ALL DONE"
