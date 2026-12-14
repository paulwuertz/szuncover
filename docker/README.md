# Firmware Artifacts Docker Image

This directory defines a multi-stage Docker image that compiles some test firmware with GCC's `-fcallgraph-info=su,da` flag and preserves their build directories under `/opt/firmwares/` so `szuncover` can generate **simple**, **board**, and **diff** reports in CI.

## Included Firmwares

- **CANnectivity** (`docker/firmwares/cannectivity/`): Builds `candlelightfd`, `usb2canfdv1`, and `lpcxpresso55s16/lpc55s16`, plus a `candlelightfd` debug variant (`-DFILE_SUFFIX=debug`) for diff reports.

## Adding Another Firmware

`docker/run_reports.sh` and `.github/workflows/firmware_reports.yml` automatically discover every folder inside `/opt/firmwares/`. To add a new firmware `<slug>`:

1. **Create `docker/firmwares/<slug>/`** containing:
   - `build.sh`: Compiles one or more board targets into `$1/boards/<board>` (and optionally a comparison build into `$1/variants/<variant>`) with `-fcallgraph-info=su,da`. Call `source /usr/local/bin/ensure_zephyr_sdk.sh "${WS_DIR}/zephyr" <toolchain>` after `west update` so the matching Zephyr SDK (`0.16.x`, `0.17.x`, `1.x`, etc.) is automatically selected via `ZEPHYR_SDK_INSTALL_DIR`.
   - `szuncover.json`: Thread stack sizes and optional `dynamic_calls` for the firmware.
   - `report_targets.env`:
     ```bash
     FIRMWARE_TITLE="My Firmware"
     PRIMARY_BUILD="boards/<primary_board>"
     BOARD_GLOB="boards/*"
     DIFF_BUILD="variants/<variant_build>"
     DIFF_REF="boards/<primary_board>"
     ```
2. **Register the builder stage in `docker/Dockerfile`**:
   - Add a `FROM zephyr-base AS <slug>-builder` stage running `/tmp/fw-spec/build.sh /opt/firmwares/<slug>`.
   - Add `COPY --from=<slug>-builder /opt/firmwares/<slug> /opt/firmwares/<slug>` to the `runtime` stage.

## Running Locally

```bash
# Build the firmware artifacts image
docker build -t szuncover-firmwares docker/

# Run simple, board, and diff reports (CLI + Markdown) using the current repo checkout
docker run --rm -v "$PWD:/workspace" szuncover-firmwares bash -lc \
  "pip install --no-cache-dir --no-build-isolation --no-deps /workspace && /workspace/docker/run_reports.sh /opt/firmwares /workspace/firmware-reports"
```
