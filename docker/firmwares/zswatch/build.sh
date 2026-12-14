#!/usr/bin/env bash
set -euo pipefail

OUT_DIR="${1:?Usage: build.sh <output-dir>}"
REF="${ZSWATCH_REF:-main}"
WS_DIR="/tmp/ws-zswatch"
CALLGRAPH_FLAGS="-fcallgraph-info=su,da"
WEST_PY="/opt/python/venv/bin/python3"
[ -x "${WEST_PY}" ] || WEST_PY="python3"

rm -rf "${WS_DIR}" "${OUT_DIR}"
mkdir -p "${WS_DIR}" "${OUT_DIR}/boards" "${OUT_DIR}/variants"

git clone --depth 1 --branch "${REF}" https://github.com/ZSWatch/ZSWatch.git "${WS_DIR}"
cd "${WS_DIR}"
git submodule update --init --recursive --depth 1
west init -l app
west update --narrow -o=--depth=1

if ! west packages pip --install; then
    for req_file in \
        zephyr/scripts/requirements-base.txt \
        nrf/scripts/requirements-base.txt \
        nrf/scripts/requirements-build.txt \
        bootloader/mcuboot/scripts/requirements.txt; do
        if [ -f "${req_file}" ]; then
            "${WEST_PY}" -m pip install --no-cache-dir -r "${req_file}"
        fi
    done
fi

# Select or install the Zephyr SDK version matching ZSWatch's pinned Zephyr/NCS tree (e.g. 0.16.x)
# shellcheck disable=SC1091
source /usr/local/bin/ensure_zephyr_sdk.sh "${WS_DIR}/zephyr" arm-zephyr-eabi

COMMIT_SHA="$(git rev-parse HEAD)"
ZEPHYR_SHA="$(git -C zephyr rev-parse HEAD)"

cat > "${OUT_DIR}/metadata.txt" <<EOF
project=ZSWatch
repo=https://github.com/ZSWatch/ZSWatch
ref=${REF}
commit=${COMMIT_SHA}
zephyr_commit=${ZEPHYR_SHA}
built_at=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
EOF

# Build multiple ZSWatch hardware targets for --boardreport
declare -A BOARDS=(
    ["watchdk_v1"]="watchdk@1/nrf5340/cpuapp"
    ["zswatch_legacy_v5"]="zswatch_legacy@5/nrf5340/cpuapp"
    ["zswatch_legacy_v4"]="zswatch_legacy@4/nrf5340/cpuapp"
)

for board_label in "${!BOARDS[@]}"; do
    board_target="${BOARDS[${board_label}]}"
    echo "=== Building ZSWatch for ${board_label} (${board_target}) ==="
    west build --no-sysbuild -p always \
        -b "${board_target}" \
        -d "${OUT_DIR}/boards/${board_label}" \
        app -- \
        -DBOARD_ROOT="${WS_DIR}/app" \
        -DEXTRA_CFLAGS="${CALLGRAPH_FLAGS}" \
        -DEXTRA_CXXFLAGS="${CALLGRAPH_FLAGS}"
done

# Build speed-optimized / debug variant of watchdk_v1 for --diff comparison
echo "=== Building ZSWatch variant for watchdk_v1 ==="
VARIANT_EXTRA_ARGS=(-DCONFIG_SPEED_OPTIMIZATIONS=y)
if [ -f "${WS_DIR}/app/boards/debug.conf" ]; then
    VARIANT_EXTRA_ARGS=(-DEXTRA_CONF_FILE=boards/debug.conf)
fi

west build --no-sysbuild -p always \
    -b "watchdk@1/nrf5340/cpuapp" \
    -d "${OUT_DIR}/variants/watchdk_v1_variant" \
    app -- \
    -DBOARD_ROOT="${WS_DIR}/app" \
    "${VARIANT_EXTRA_ARGS[@]}" \
    -DEXTRA_CFLAGS="${CALLGRAPH_FLAGS}" \
    -DEXTRA_CXXFLAGS="${CALLGRAPH_FLAGS}"

# Verify that GCC callgraph (.ci) files were produced
for check_dir in "${OUT_DIR}"/boards/* "${OUT_DIR}"/variants/*; do
    if [ -z "$(find "${check_dir}" -name '*.ci' -print -quit)" ]; then
        echo "ERROR: No .ci files generated in ${check_dir}" >&2
        exit 1
    fi
done

rm -rf "${WS_DIR}"
