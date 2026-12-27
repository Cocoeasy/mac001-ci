# mac001 on liuqin 8 GB / 128 GB

The optional `package_128` workflow builds the offline macOS 27.3 (26C5035r) image set from QPRS-6/liuqin-MacOS at `c58399b7296577c1927d0ce23e5c88d6f9249955`. It needs a public age X25519 recipient. Keep the private identity outside both repositories. Leave `kernel_only` off.

The overlay edits only a disposable checkout. It preserves the upstream 8 GB memory map and CSOT touch selection. It disables Wi-Fi and Bluetooth because the board firmware and wireless userspace inputs are absent. The Data seed has no preconfigured account. Setup Assistant may request online activation. Host checks cannot establish panel compatibility, successful activation or desktop access.

LUN 0 must use 30,491,648 blocks of 4096 bytes with the primary GPT header at LBA 1 and its array at LBA 2. The measured stock table has 64 entries of 128 bytes each. A 128-entry table is also supported. Both require usable LBAs 6–30,491,642 and Android `userdata` starting at 2,758,144. The driver checks the physical LUN size with SCSI READ CAPACITY before reading the GPT. It requires a separate, unique `hfs` after `userdata`, exactly 8,388,608 blocks. It verifies GPT checksums, partition bounds and overlap before reading the manifest. The root, 14 GiB Data overlay, bitmap and 1 GiB reserve use offsets inside `hfs`. No operation here creates space. The measured Android-only layout has no `hfs` and cannot boot this set.

`shim-boot-liuqin-mac001.img` is the normal boot. **The `-hfs-init.img` variant requests a reset of macOS Data.** The sparse root is `hfs-root-liuqin-mac001.simg`. No device commands run in this workflow.

Only encrypted files are uploaded for one day. Download all five artifacts with `gh run download RUN_ID --dir DOWNLOAD_DIR`. Use Python 3.11+ and age 1.4 to run `python liuqin128/delivery.py receive AGE_EXE NEW_OUTPUT_DIR IDENTITY DOWNLOAD_DIR MANIFEST_SHA256` from the CI checkout. Obtain the manifest digest from the encryption step in the selected run. Use a private output directory outside the source tree. Files appear after all three hashes match.
