#!/bin/bash
set -euo pipefail
board=cf6944fe01ab094b44af5ac55a6429b9d60e8915
kernel=dc6ab6956db52588e23c08cd8632b72dba9114e3
fetch() {
    git init -q "$1"
    git -C "$1" fetch --quiet --no-tags --depth=1 "https://github.com/yzddmr6/$2.git" "$3"
    git -C "$1" checkout -q --detach FETCH_HEAD
    test "$(git -C "$1" rev-parse HEAD)" = "$3"
}
fetch board xiaomipad-6pro-mainline "$board"
fetch linux linux-sm8450-liuqin "$kernel"
grep -F 'KLUDG4UHGC-B0E1' linux/drivers/ufs/host/ufs-qcom.c
export ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu-
export KBUILD_BUILD_USER=rescue KBUILD_BUILD_HOST=liuqin KBUILD_BUILD_VERSION=1
export KBUILD_BUILD_TIMESTAMP="$(git -C linux show -s --format=%cI HEAD)"
mkdir result out
kmake=(make -C linux O="$PWD/out" RUSTC=false CC="$(realpath "$(command -v aarch64-linux-gnu-gcc)")")
"${kmake[@]}" defconfig
mapfile -t fragments < <(python3 -c 'import json; print(*( "board/"+x for x in json.load(open("board/kernel/source.json"))["config_fragments"]),sep="\n")')
test "${#fragments[@]}" = 12
sh linux/scripts/kconfig/merge_config.sh -m -O out out/.config "${fragments[@]}"
"${kmake[@]}" olddefconfig
sha256sum out/.config
# No automatic storage assembly, no built-in ramdisk, no local firmware.
linux/scripts/config --file out/.config -e USB_CONFIGFS_ACM -e USB_DWC3 -e USB_ROLE_SWITCH -e BLK_DEV_SD -e DEVTMPFS -e BLK_DEV_INITRD -e RD_GZIP -d MD -d BLK_DEV_MD -d SCSI_UFS_BSG --set-str INITRAMFS_SOURCE '' --set-str EXTRA_FIRMWARE ''
"${kmake[@]}" olddefconfig
check_config() {
    for sym in USB_DWC3 USB_CONFIGFS USB_CONFIGFS_ACM USB_F_ACM USB_U_SERIAL USB_ROLE_SWITCH DEVTMPFS BLK_DEV_INITRD RD_GZIP BLK_DEV_SD SCSI_UFS_QCOM PHY_QCOM_QMP_UFS POWER_RESET_QCOM_PON CONFIGFS_FS SYSFS PROC_FS TTY; do
        grep -x "CONFIG_${sym}=y" out/.config || { echo "Missing $sym"; return 1; }
    done
    if grep -x 'CONFIG_BLK_DEV_MD=y' out/.config; then return 1; fi
    grep -Fx 'CONFIG_INITRAMFS_SOURCE=""' out/.config
    grep -Fx 'CONFIG_EXTRA_FIRMWARE=""' out/.config
}
check_config
"${kmake[@]}" -s -j"$(nproc)" Image qcom/sm8475-xiaomi-liuqin.dtb
check_config
test -z "$(git -C linux status --porcelain)"
gzip -9n < out/arch/arm64/boot/Image > result/Image.gz
cp out/arch/arm64/boot/dts/qcom/sm8475-xiaomi-liuqin.dtb result/
cp out/.config result/kernel.config
printf '%s\n' "$board" "$kernel" "$GITHUB_SHA" > result/revisions
(cd result && sha256sum Image.gz *.dtb kernel.config revisions > SHA256SUMS)
