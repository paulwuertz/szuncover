#!/usr/bin/env bash
# Ensures a Zephyr SDK compatible with <zephyr-dir> and containing <toolchain>
# is available under /opt/toolchains and exported via ZEPHYR_SDK_INSTALL_DIR.
#
# Usage (must be sourced so ZEPHYR_SDK_INSTALL_DIR is exported to caller):
#   source /usr/local/bin/ensure_zephyr_sdk.sh <zephyr-base-dir> [toolchain]

_install_zephyr_sdk_version() {
    local install_ver="$1"
    local toolchain="$2"
    local toolchains_root="${3:-/opt/toolchains}"
    local sdk_dest="${toolchains_root}/zephyr-sdk-${install_ver}"
    local host_arch
    host_arch="$(uname -m)"

    mkdir -p "${toolchains_root}"

    if [ ! -d "${sdk_dest}" ]; then
        local archive="zephyr-sdk-${install_ver}_linux-${host_arch}_minimal.tar.xz"
        local url="https://github.com/zephyrproject-rtos/sdk-ng/releases/download/v${install_ver}/${archive}"
        echo "=== Downloading Zephyr SDK ${install_ver} (${host_arch} minimal) ==="
        curl -fL --retry 3 -o "/tmp/${archive}" "${url}"
        tar -xf "/tmp/${archive}" -C "${toolchains_root}"
        rm -f "/tmp/${archive}"
    fi

    if [ ! -d "${sdk_dest}/${toolchain}" ]; then
        echo "=== Setting up Zephyr SDK ${install_ver} toolchain ${toolchain} + host tools ==="
        (cd "${sdk_dest}" && ./setup.sh -t "${toolchain}" -h -c)
    fi
}

_ensure_zephyr_sdk() {
    local zephyr_dir="${1:?Usage: source ensure_zephyr_sdk.sh <zephyr-dir> [toolchain]}"
    local toolchain="${2:-arm-zephyr-eabi}"
    local toolchains_root="${ZEPHYR_TOOLCHAINS_ROOT:-/opt/toolchains}"
    local req_ver=""

    # Prefer explicit version in FindHostTools.cmake / FindZephyr-sdk.cmake if lower/older,
    # or SDK_VERSION file in the Zephyr tree.
    if [ -f "${zephyr_dir}/SDK_VERSION" ]; then
        req_ver="$(tr -d '[:space:]' < "${zephyr_dir}/SDK_VERSION")"
    fi
    if [ -z "${req_ver}" ]; then
        req_ver="$(
            grep -Eh 'find_package\(Zephyr-sdk[[:space:]]+[0-9]+\.[0-9]+' \
                "${zephyr_dir}/cmake/modules/FindHostTools.cmake" \
                "${zephyr_dir}/cmake/modules/FindZephyr-sdk.cmake" 2>/dev/null \
                | grep -Eo '[0-9]+\.[0-9]+(\.[0-9]+)?' \
                | head -n1 || true
        )"
    fi

    if [ -z "${req_ver}" ]; then
        echo "Could not detect required Zephyr SDK version from ${zephyr_dir}; keeping ZEPHYR_SDK_INSTALL_DIR=${ZEPHYR_SDK_INSTALL_DIR:-unset}"
        return 0
    fi

    local req_major="${req_ver%%.*}"
    local req_rest="${req_ver#*.}"
    local req_minor="${req_rest%%.*}"

    # Search already-installed SDKs under /opt/toolchains (newest version first)
    local candidate_dirs=()
    if [ -d "${toolchains_root}" ]; then
        while IFS= read -r dir; do
            [ -n "${dir}" ] && candidate_dirs+=("${dir}")
        done < <(find "${toolchains_root}" -maxdepth 1 -mindepth 1 -type d -name 'zephyr-sdk-*' | sort -V -r)
    fi

    local sdk_dir cur_ver cur_major cur_rest cur_minor
    for sdk_dir in "${candidate_dirs[@]}"; do
        [ -f "${sdk_dir}/sdk_version" ] || continue
        cur_ver="$(tr -d '[:space:]' < "${sdk_dir}/sdk_version")"
        cur_major="${cur_ver%%.*}"
        cur_rest="${cur_ver#*.}"
        cur_minor="${cur_rest%%.*}"

        if [ "${cur_major}" = "${req_major}" ] && [ "${cur_minor}" -ge "${req_minor}" ] && [ -d "${sdk_dir}/${toolchain}" ]; then
            export ZEPHYR_SDK_INSTALL_DIR="${sdk_dir}"
            echo "=== Selected Zephyr SDK ${cur_ver} at ${ZEPHYR_SDK_INSTALL_DIR} (workspace requested ${req_ver}) ==="
            return 0
        fi
    done

    # No compatible SDK installed yet (or missing requested architecture toolchain): install it
    local install_ver="${req_ver}"
    if ! [[ "${install_ver}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        case "${req_major}.${req_minor}" in
            0.15) install_ver="0.15.2" ;;
            0.16) install_ver="0.16.8" ;;
            0.17) install_ver="0.17.0" ;;
            1.0)  install_ver="1.0.1" ;;
            *)    install_ver="${req_major}.${req_minor}.0" ;;
        esac
    fi

    _install_zephyr_sdk_version "${install_ver}" "${toolchain}" "${toolchains_root}"
    export ZEPHYR_SDK_INSTALL_DIR="${toolchains_root}/zephyr-sdk-${install_ver}"
    echo "=== Installed & selected Zephyr SDK ${install_ver} at ${ZEPHYR_SDK_INSTALL_DIR} ==="
}

if [[ "${BASH_SOURCE[0]}" != "${0}" ]]; then
    _ensure_zephyr_sdk "$@"
elif [[ "${1:-}" == "--preinstall" ]]; then
    _install_zephyr_sdk_version "${2:?SDK version required}" "${3:-arm-zephyr-eabi}"
else
    echo "ERROR: ensure_zephyr_sdk.sh must be sourced (e.g. 'source ensure_zephyr_sdk.sh <zephyr-dir> <toolchain>')" >&2
    exit 1
fi
