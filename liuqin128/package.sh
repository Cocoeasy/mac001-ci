#!/bin/bash
# Run from the disposable upstream checkout after the bootstrap and runtime stages.
set -eo pipefail
source ./env.sh
set -u
runtime="$LIUQIN_MAC/migration/build/runtime"
out="$CORE/out/liuqin/macos-27.3-26C5035r/liuqin_macos27"
seed="$CORE/build/ram-data-14g.dbr"
common=(-D ../device --data-ramdisk "$seed" --owner-trust-cache "$runtime/owner-trust.bundle" --gpu-addon "$runtime/desktop-addon.bin")
for part in "$seed" "$runtime/owner-trust.bundle" "$runtime/desktop-addon.bin"; do test -s "$part"; done
if [[ ${USE_XNU_CACHE:-} == success ]] && ccache -z; then
  export CCACHE="$RUNNER_TEMP/mac001-bin/xnu-cc"
fi
run_stage() {
  local step=$1
  shift
  echo "Building $step"
  "$@" > "$RUNNER_TEMP/$step.log" 2>&1 || { tail -40 "$RUNNER_TEMP/$step.log"; return 1; }
}
cd "$CORE"
run_stage final-kernel ./unixnu build kernel "${common[@]}"
file "$out/kernel/kernel.macho" | grep 'Mach-O.*arm64'
if [[ -n ${CCACHE:-} ]]; then ccache -s || true; fi
for variant in main init; do
  opts=(--unique-chip-id 0x4c51000000000001)
  if [[ $variant == init ]]; then opts+=(--kernel-arg data-reset=1); fi
  run_stage "payload-$variant" ./unixnu build payload "${common[@]}" "${opts[@]}"
  run_stage "shim-$variant" bash "$LIUQIN_MAC/scripts/build-payload-variant-mac001.sh" "$variant"
  payload="$LIUQIN_MAC/build/mac001/$variant/payload"
  cmp "$payload/kernel.macho.gpuaddon" "$runtime/desktop-addon.bin"
  cmp "$payload/kernel.macho.trustcache" "$runtime/owner-trust.bundle"
  cmp "$payload/scratch-data.img" "$seed"
  cmp "$payload/kernel.macho.vroot" "$out/tree/build/sheng-source-storage/root-policies.bin"
done
cd "$LIUQIN_MAC"
# The previous root stage already checked every sparse chunk and the Data window.
python3 -E - <<'PY'
import runpy
check = runpy.run_path('scripts/verify-hfs-mac001.py')['check_boot']
check('shim-boot-liuqin-mac001.img', False)
check('shim-boot-liuqin-mac001-hfs-init.img', True)
PY
