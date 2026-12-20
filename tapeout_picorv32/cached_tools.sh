#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
root=$(realpath ..)
pdk_root=$(realpath "${1:?Pass the existing directory containing sky130A}")
shift
image=ghcr.io/librelane/librelane:3.0.17
docker image inspect "$image" >/dev/null
run_mounts=()
if [[ -n ${PICORV32_RUNS_DIR:-} ]]; then
    runs=$(realpath -e "$PICORV32_RUNS_DIR")
    temporary=$(mktemp -d "$(dirname "$runs")/tool-tmp.XXXXXX")
    run_mounts+=(--mount "type=bind,src=$runs,dst=/repo/tapeout_picorv32/runs"
                  --mount "type=bind,src=$temporary,dst=/tmp")
fi
docker run --rm --pull=never --network=none --memory=2700m --memory-swap=4g --cpus=2 \
    --user "$(id -u):$(id -g)" \
    --mount "type=bind,src=$root,dst=/repo" \
    --mount "type=bind,src=$pdk_root,dst=/pdk,readonly" \
    "${run_mounts[@]}" \
    --workdir /repo/tapeout_picorv32 --env PYTHONPATH=/repo/tapeout_picorv32/.work/container_vendor \
    --env HOME=/tmp --env QT_QPA_PLATFORM=offscreen --env PYTHONDONTWRITEBYTECODE=1 \
    "$image" python3 "$@"
