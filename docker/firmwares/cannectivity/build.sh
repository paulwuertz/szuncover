#!/usr/bin/env bash
set -euo pipefail

OUT_DIR="${1:?Usage: build.sh <output-dir>}"
REF="${CANNECTIVITY_REF:-main}"
WS_DIR="/tmp/ws-cannectivity"
CALLGRAPH_FLAGS="-fcallgraph-info=su,da"
WEST_PY="/opt/python/venv/bin/python3"
[ -x "${WEST_PY}" ] || WEST_PY="python3"

rm -rf "${WS_DIR}" "${OUT_DIR}"
mkdir -p "${WS_DIR}" "${OUT_DIR}/boards" "${OUT_DIR}/variants"

west init -m https://github.com/CANnectivity/cannectivity --mr "${REF}" "${WS_DIR}"
cd "${WS_DIR}"
west update --narrow -o=--depth=1
west packages pip --install || "${WEST_PY}" -m pip install --no-cache-dir -r zephyr/scripts/requirements-base.txt

# Select or install the Zephyr SDK version matching this workspace's Zephyr tree
# shellcheck disable=SC1091
source /usr/local/bin/ensure_zephyr_sdk.sh "${WS_DIR}/zephyr" arm-zephyr-eabi

COMMIT_SHA="$(git -C cannectivity rev-parse HEAD)"
ZEPHYR_SHA="$(git -C zephyr rev-parse HEAD)"

cat > "${OUT_DIR}/metadata.txt" <<EOF
project=CANnectivity
repo=https://github.com/CANnectivity/cannectivity
ref=${REF}
commit=${COMMIT_SHA}
zephyr_commit=${ZEPHYR_SHA}
built_at=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
EOF

# Build multiple boards for --boardreport (candlelightfd also serves as primary & diff reference)
declare -A BOARDS=(
    ["candlelightfd"]="candlelightfd"
    ["usb2canfdv1"]="usb2canfdv1"
    ["lpcxpresso55s16"]="lpcxpresso55s16/lpc55s16"
)

for board_label in "${!BOARDS[@]}"; do
    board_target="${BOARDS[${board_label}]}"
    echo "=== Building CANnectivity for ${board_label} (${board_target}) ==="
    west build --no-sysbuild -p always \
        -b "${board_target}" \
        -d "${OUT_DIR}/boards/${board_label}" \
        cannectivity/app -- \
        -DEXTRA_CFLAGS="${CALLGRAPH_FLAGS}" \
        -DEXTRA_CXXFLAGS="${CALLGRAPH_FLAGS}"
done

# Build debug variant of candlelightfd for --diff comparison against release candlelightfd
echo "=== Building CANnectivity debug variant for candlelightfd ==="
west build --no-sysbuild -p always \
    -b candlelightfd \
    -d "${OUT_DIR}/variants/candlelightfd_debug" \
    cannectivity/app -- \
    -DFILE_SUFFIX=debug \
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
