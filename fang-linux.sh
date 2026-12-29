#!/bin/bash
# Compile the public Linux environment with an empty placeholder pack. No tablet or Apple files.
set -euo pipefail
umask 077
export LIUQIN_RAM_GB=8 PYTHONDONTWRITEBYTECODE=1 GIT_TERMINAL_PROMPT=0
fetch() {
  git init -q "$1"
  git -C "$1" fetch -q --depth=1 --no-tags "https://github.com/$2.git" "$3"
  git -C "$1" checkout -q --detach FETCH_HEAD
  [[ $(git -C "$1" rev-parse HEAD) == "$3" ]]
}
echo 'Fetching pinned device, EDK II and reader sources'
read -r device_rev version < <(python3 -I fang-pack.py pins)
fetch device fangjiejiee/xiaomi-pad-6pro-2-macos "$device_rev"
fetch edk2 microsoft/mu_basecore cfb93724a06ff86ff5ba971413368a7809ee42a5
fetch core/drivers/RamBlock UniXNU/RamBlock 847e7207056bd9d2b93543b43cc272fdf6ebf57d
echo 'Installing build dependencies'
sudo apt-get -qq update
sudo apt-get -qq install -y --no-install-recommends python3-fonttools gcc-aarch64-linux-gnu libc6-dev-arm64-cross clang lld llvm device-tree-compiler zstd mtools dosfstools python3-cryptography liblzfse1 libssl-dev make > /dev/null
echo 'Checking installer with synthetic data'
/usr/bin/python3 device/scripts/check-installer.py --core core > "$RUNNER_TEMP/selftest.log" 2>&1 || {
  echo 'Synthetic check failed'
  grep -Eo 'line [0-9]+, in [a-zA-Z_]+|[a-zA-Z]+Error:' "$RUNNER_TEMP/selftest.log" | tail -8 || true
  exit 1
}
mkdir linux-base placeholder
printf '{"version":"%s","files":{},"placeholder":true}\n' "$version" > placeholder/pack.json
echo 'Building 8 GB Linux environment'
/usr/bin/python3 device/scripts/build-installer.py --pack placeholder --edk2 edk2 linux-base/base.img > "$RUNNER_TEMP/linux.log" 2>&1 || {
  grep -Eo 'HTTP Error [0-9]{3}|[a-zA-Z]+Error:|not the file installer/inputs.toml names|No such file or directory|undefined reference' "$RUNNER_TEMP/linux.log" | sort -u || true
  exit 1
}
echo 'Linux base built with placeholder pack'
