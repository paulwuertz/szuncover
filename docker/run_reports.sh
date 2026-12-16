#!/usr/bin/env bash
# Runs simple, board, and diff szuncover reports (both CLI text and Markdown)
# across every firmware directory discovered under FIRMWARES_ROOT.
set -euo pipefail

FIRMWARES_ROOT="${1:-/opt/firmwares}"
REPORTS_OUT="${2:-./firmware-reports}"
SZUNCOVER_CMD="${SZUNCOVER_CMD:-szuncover}"

if [ ! -d "${FIRMWARES_ROOT}" ]; then
    echo "ERROR: Firmwares root directory not found: ${FIRMWARES_ROOT}" >&2
    exit 1
fi

mkdir -p "${REPORTS_OUT}"
SUMMARY_FILE="${REPORTS_OUT}/SUMMARY.md"

cat > "${SUMMARY_FILE}" <<'EOF'
# Firmware Stack Usage Reports

Generated automatically by `szuncover` across pre-built Zephyr firmware artifacts.

| Firmware | Commit | Simple Report | Board Report | Diff Report |
| :--- | :--- | :--- | :--- | :--- |
EOF

run_szuncover_capture() {
    local output_file="$1"
    shift
    local rc=0
    # Capture both stdout and stderr (Python logging emits to stderr by default)
    # shellcheck disable=SC2086
    ${SZUNCOVER_CMD} "$@" > "${output_file}" 2>&1 || rc=$?

    # Exit code 0 = no overflow; exit code 1 without traceback = stack overflow detected.
    # Any other exit code or a Python Traceback indicates an actual tool failure.
    if grep -q "Traceback (most recent call last):" "${output_file}"; then
        echo "ERROR: Python traceback while generating ${output_file}:" >&2
        cat "${output_file}" >&2
        return 1
    fi
    if [ "${rc}" -ne 0 ] && [ "${rc}" -ne 1 ]; then
        echo "ERROR: szuncover exited with unexpected code ${rc} for ${output_file}:" >&2
        cat "${output_file}" >&2
        return 1
    fi

    if [ "${rc}" -eq 0 ]; then
        echo "ok"
    else
        echo "overflow (exit 1)"
    fi
}

found_any=0
for fw_dir in "${FIRMWARES_ROOT}"/*; do
    [ -d "${fw_dir}" ] || continue
    targets_env="${fw_dir}/report_targets.env"
    config_json="${fw_dir}/szuncover.json"
    if [ ! -f "${targets_env}" ] || [ ! -f "${config_json}" ]; then
        echo "Skipping ${fw_dir} (missing report_targets.env or szuncover.json)"
        continue
    fi
    found_any=1

    fw_slug="$(basename "${fw_dir}")"
    fw_out="${REPORTS_OUT}/${fw_slug}"
    mkdir -p "${fw_out}"

    # Load firmware target definitions in a subshell-safe manner
    FIRMWARE_TITLE="${fw_slug}"
    PRIMARY_BUILD=""
    BOARD_GLOB=""
    DIFF_BUILD=""
    DIFF_REF=""
    # shellcheck disable=SC1090
    source "${targets_env}"

    if [ -f "${fw_dir}/metadata.txt" ]; then
        cp "${fw_dir}/metadata.txt" "${fw_out}/metadata.txt"
    fi
    cp "${config_json}" "${fw_out}/szuncover.json"

    fw_commit="unknown"
    if [ -f "${fw_dir}/metadata.txt" ]; then
        fw_commit="$(grep -E '^commit=' "${fw_dir}/metadata.txt" | head -n1 | cut -d= -f2 | cut -c1-10 || echo "unknown")"
    fi

    echo "=== Running szuncover reports for ${FIRMWARE_TITLE} (${fw_slug}) ==="

    simple_status="n/a"
    if [ -n "${PRIMARY_BUILD}" ]; then
        run_szuncover_capture "${fw_out}/simple_report.txt" \
            --build_dir "${fw_dir}/${PRIMARY_BUILD}" \
            --config_file "${config_json}" > /dev/null
        run_szuncover_capture "${fw_out}/simple_report.log" \
            --build_dir "${fw_dir}/${PRIMARY_BUILD}" \
            --config_file "${config_json}" \
            --json "${fw_out}/simple_report.json" > /dev/null
        rm -f "${fw_out}/simple_report.log"
        simple_status="$(run_szuncover_capture "${fw_out}/simple_report.md" \
            --build_dir "${fw_dir}/${PRIMARY_BUILD}" \
            --config_file "${config_json}" \
            --md)"
    fi

    board_status="n/a"
    if [ -n "${BOARD_GLOB}" ]; then
        run_szuncover_capture "${fw_out}/board_report.txt" \
            --boardreport "${fw_dir}/${BOARD_GLOB}" \
            --config_file "${config_json}" > /dev/null
        run_szuncover_capture "${fw_out}/board_report.log" \
            --boardreport "${fw_dir}/${BOARD_GLOB}" \
            --config_file "${config_json}" \
            --json "${fw_out}/board_report.json" > /dev/null
        rm -f "${fw_out}/board_report.log"
        board_status="$(run_szuncover_capture "${fw_out}/board_report.md" \
            --boardreport "${fw_dir}/${BOARD_GLOB}" \
            --config_file "${config_json}" \
            --md)"
    fi

    diff_status="n/a"
    if [ -n "${DIFF_BUILD}" ] && [ -n "${DIFF_REF}" ]; then
        run_szuncover_capture "${fw_out}/diff_report.txt" \
            --build_dir "${fw_dir}/${DIFF_BUILD}" \
            --ref "${fw_dir}/${DIFF_REF}" \
            --config_file "${config_json}" > /dev/null
        run_szuncover_capture "${fw_out}/diff_report.log" \
            --build_dir "${fw_dir}/${DIFF_BUILD}" \
            --ref "${fw_dir}/${DIFF_REF}" \
            --config_file "${config_json}" \
            --json "${fw_out}/diff_report.json" > /dev/null
        rm -f "${fw_out}/diff_report.log"
        diff_status="$(run_szuncover_capture "${fw_out}/diff_report.md" \
            --build_dir "${fw_dir}/${DIFF_BUILD}" \
            --ref "${fw_dir}/${DIFF_REF}" \
            --config_file "${config_json}" \
            --md)"
    fi

    echo "| **${FIRMWARE_TITLE}** (\`${fw_slug}\`) | \`${fw_commit}\` | ${simple_status} | ${board_status} | ${diff_status} |" >> "${SUMMARY_FILE}"
done

if [ "${found_any}" -eq 0 ]; then
    echo "ERROR: No valid firmware directories found in ${FIRMWARES_ROOT}" >&2
    exit 1
fi

# Append CLI framed-table previews into SUMMARY.md for quick inspection in GitHub Actions Job Summary
for fw_out in "${REPORTS_OUT}"/*; do
    [ -d "${fw_out}" ] || continue
    fw_slug="$(basename "${fw_out}")"
    {
        echo ""
        echo "## ${fw_slug}"
        if [ -f "${fw_out}/simple_report.txt" ]; then
            echo ""
            echo "### Simple Report (CLI)"
            echo '```text'
            cat "${fw_out}/simple_report.txt"
            echo '```'
        fi
        if [ -f "${fw_out}/board_report.txt" ]; then
            echo ""
            echo "### Board Report (CLI)"
            echo '```text'
            cat "${fw_out}/board_report.txt"
            echo '```'
        fi
        if [ -f "${fw_out}/diff_report.txt" ]; then
            echo ""
            echo "### Diff Report (CLI)"
            echo '```text'
            cat "${fw_out}/diff_report.txt"
            echo '```'
        fi
    } >> "${SUMMARY_FILE}"
done

echo "Reports successfully written to ${REPORTS_OUT}"
