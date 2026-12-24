# Pad Go (`OPD2305`) — Fastboot, Rollback, and CI Notes

Working notes captured so everything is ready when continuing on a laptop with USB/tablet access.

## 1. Bootloader `fastboot` vs. Userspace `fastbootd`

`OPD2305` uses **Dynamic Partitions (Virtual A/B)**. Logical OS partitions (`system`, `system_ext`, `product`, `vendor`, `odm`, `my_*`) live inside the physical `super` container.

Use **both** modes in this exact order:

1. **Bootloader `fastboot` (`is-userspace: no`)** — *once*, to unlock the bootloader:
   - Enable *OEM unlocking* and *USB debugging* in Developer Options.
   - `adb reboot bootloader` → verify `fastboot devices` → `fastboot flashing unlock` (wipes all data; shows a ~5s orange warning on every boot).
2. **Stock `fastbootd` (`is-userspace: yes`)** — to flash logical OS partitions inside `super`:
   - `adb reboot fastboot` (or `fastboot reboot fastboot` while stock `boot` + `vendor_boot` are installed).
   - Run the 3 safety checks before every flash:
     - `fastboot getvar is-userspace` → must say `yes`
     - `fastboot getvar current-slot` → record `a` or `b` (never change slots)
     - `fastboot getvar snapshot-update-status` → must say `none` (if not, run `fastboot snapshot-update cancel` and re-check)
   - Flash in order:
     - `fastboot flash product product.img`
     - `fastboot flash system_ext system_ext.img`
     - `fastboot flash system system.img`
3. **Bootloader `fastboot` (`is-userspace: no`)** — to flash physical boot/verification partitions:
   - `fastboot reboot bootloader` → verify `is-userspace: no` and same `current-slot`.
   - Flash in order:
     - `fastboot flash boot boot.img`
     - `fastboot flash vendor_boot vendor_boot.img`
     - `fastboot flash vbmeta_system vbmeta_system.img`
     - `fastboot flash vbmeta_vendor vbmeta_vendor.img`
     - `fastboot flash vbmeta vbmeta.img`
4. **Recovery → Format data → Reboot** (first boot takes several minutes).

### Never run these commands on a modified system
- `fastboot set_active` (Virtual A/B slot toggling can leave an unpopulated slot active)
- `fastboot erase super`
- `fastboot flashing lock` while a custom ROM is installed (risks bricking)

### Why stock `fastbootd` matters
`fastbootd` runs inside the recovery ramdisk (`boot` + `vendor_boot`). The unofficial XDA LineageOS 23.2 (`OPD2305`) build reports that custom recovery's `Apply update` and `Enter fastboot` freeze because its boot-control service does not start. Keeping the hardware bootloader intact lets you recover anytime by flashing stock `boot`, `vendor_boot`, and `vbmeta` in `fastboot`, then running `fastboot reboot fastboot` to regain working **stock `fastbootd`**.

## 2. Firmware Version Lock (`3101` vs. `2901`)

- This repo (`stock-lock.json`) is pinned to **OxygenOS `OPD2305_14.0.0.3101`**.
- The community XDA LineageOS 23.2 (Android 16) build strictly requires **OxygenOS `OPD2305_14.0.0.2901`**.
- **Never mix images across `3101` and `2901`.** Check *Settings → About device → Version* on the tablet before flashing anything.

## 3. Reverting to 100% Stock Factory Condition

Keep the official full OxygenOS OTA (`payload.bin`) extracted on the PC with verified SHA-256 checksums **before** flashing any custom image:

1. In real bootloader `fastboot`, flash stock `boot.img`, `vendor_boot.img`, and `vbmeta.img`.
2. Run `fastboot reboot fastboot` to enter **stock `fastbootd`**.
3. Flash stock `product.img`, `system_ext.img`, and `system.img`.
4. Return to bootloader (`fastboot reboot bootloader`), flash stock `vbmeta_system.img` and `vbmeta_vendor.img`.
5. Reboot to stock recovery, **Format data**, and verify stock OxygenOS boots cleanly.
6. Only once 100% stock boots normally, optionally run `fastboot flashing lock`.

## 4. "Dual Boot" / `super` Ceiling & DSU

- **`super` cannot cleanly dual-boot two full ROMs:** `reference.json` records a `main_b` ceiling of `5,387,640,832` bytes (~5.02 GiB) for `system` alongside stock `vendor`/`odm`/`my_*`, and two Android builds cannot share an FBE-encrypted `/data` partition.
- **DSU (Dynamic System Updates)** is the safe try-first option: stores a guest GSI `system.img` + temporary `userdata` in free `/data` space without touching `super`. Rebooting returns straight to stock. (Still requires an unlocked bootloader for unsigned builds, and still runs on top of the stock `3101` kernel/vendor.)

## 5. Known Custom ROM Trade-offs (`OPD2305`)

- No OxygenOS closed-source face unlock (use PIN/pattern + Extend Unlock).
- Play Integrity / Play Protect certification and Netflix HD playback are not guaranteed even if Widevine L1 is reported (fine for YouTube, web browsing, WhatsApp).

## 6. CI Image Build Architecture (Modeled on `projectsolstice/mercury`)

Measured baseline on free `ubuntu-24.04` (run `51476532632`, cancelled at 5h 50m):
- `repo sync -j4`: 21m 51s (97G / 101G = 99% full before cleanup)
- `graph.sh` (`m -j2 nothing`): 1h 34m 43s (**18.4 GB peak swap**, **565,732 `memory.high` stalls** because `GOMEMLIMIT=11GiB` > `memory.high=10GiB`)
- `m -j3 emu_img_zip`: 3h 50m 51s → cancelled at **26% (`48,598 / 184,752` actions)**, ~3.5 actions/s (~14.6h projected cold build)

Applied improvements in this repo:
1. **`scripts/ghcr_cache.py`** — stdlib-only chunked OCI pack client for `ghcr.io/<owner>/pad-go-build-cache` (bypasses GitHub's 10 GiB Actions cache limit; cross-host redirects strip `Authorization`; `CACHE_PUSH=0` enforces read-only mode).
2. **`emulator/graph.sh` + `emulator/pack_graph.sh`** — lowered `GOMEMLIMIT` to `9GiB` below `memory.high=11GiB` to eliminate kernel throttling; saves `revisions-<key>` and `graph-<key>` to GHCR.
3. **`emulator/build_checkpoint.sh`** — Mercury-style time-budgeted compile (`timeout --kill-after=2m` invoking `build/soong/soong_ui.bash --make-mode` directly); on budget hit, packs only newly modified `out/` files into a zstd checkpoint pack, appends it to `index-<key>`, and exits `0` so the next dispatch resumes instead of losing progress.
4. **`.github/workflows/image.yml`** — split into `graph` → `build` jobs with async background disk cleanup, `compress=zstd:1,noatime` Btrfs, `repo sync -j16 --optimized-fetch --prune`, `+10 GiB` more workspace disk in `build`, `-j4`, and a `runner` input so a self-hosted 16–32 vCPU / 64 GiB build box can be plugged in later without changing workflow logic.
5. **`.github/workflows/prune-cache.yml`** — dry-run-by-default GHCR cache pruning modeled on Mercury's `prune-bst-cache.yml`.

### Next steps toward a flashable ARM64 `OPD2305` PixelOS image
- Finish the `emulator` image run (either resuming GHCR checkpoints across free runs or pointing `-f runner=<self-hosted>` at a fast build VM).
- Resolve the two documented hardware blockers in `README.md` and `compat/README.md`:
  - **SELinux conflict:** `proc_dirty` (PixelOS) vs. `proc_vm_dirty` (stock `3101`) on `/proc/sys/vm/dirty_writeback_centisecs`, plus remaining `neverallow` checks.
  - **VINTF / FCM 6 → 7:** stock `3101` vendor targets FCM 6 (VNDK 31) while Android 17 matrices start at 7 (`bluetooth.audio` HIDL 2.1 vs. AIDL, `health` 2.1, `wifi.hostapd` 1.3, `wifi.supplicant` 1.4).
- Add a parallel `slice` matrix once a `graph-<key>` pack is live in GHCR and `out/soong/build.ninja` targets can be partitioned cleanly.
- Consider disabling `PRODUCT_MODULE_BUILD_FROM_SOURCE := true` on the real ARM64 target (saves tens of thousands of Mainline APEX / Cronet / XLA actions).
- Build a real `OPD2305` `fastboot` / `fastbootd` flashing helper script separately from `scripts/*.sh` (note `tests/test_pad.py` enforces no `adb`/`fastboot` references inside `scripts/*.sh`).

## 7. Official PixelOS Maintainer Guidelines & QPR2 Notes

Per PixelOS's official docs (`blog.pixelos.net/docs/maintainers/device-requirements` and `blog.pixelos.net/docs/maintainers/guide/building-pixelos`, updated 2026-12-18):

- **Hard rules (MUST / MUST NOT):**
  - Build `user` or `userdebug`, **SELinux Enforcing**, encryption enabled per stock.
  - Never use `IGNORE_SELINUX_NEVERALLOWS := true` or `RemovePackages`.
  - No root solutions (Magisk/KernelSU/APatch/SukiSU) in device or kernel trees.
  - No unused props, overlays, packages, placebo tweaks, or overclocking.
  - Avoid `vendorsetup.sh` unless genuinely needed.
  - Ship PixelOS Recovery as the default recovery (note `OPD2305` fastbootd/boot-control caveat from Section 1 so PixelOS Recovery's boot-control HAL works on hardware!).
  - Keep public kernel sources (GPLv2) when released by OEM; avoid prebuilt stock kernels when source exists.
- **QPR2-specific notes for `OPD2305`:**
  - Verify `CONFIG_PSI` is enabled in the kernel (QPR2 `lmkd` boots to a black screen without PSI).
  - C++ compiles as `gnu++23` with stricter libc++ headers and Soong module variants.
  - Status icons lost 4dp end padding in QPR2 — add it in the overlay if needed.
  - On Ubuntu 24.04 hosts: `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0` fixes `Build sandboxing disabled due to nsjail error`.
- **PixelOS's official fast-build recipe (for a 64 GiB build host):**
  - Android 17 QPR2 defaults to **Siso** with built-in REAPI remote caching: `USE_CCACHE=1`, `USE_RBE=true`, `USE_RBEPROXY=false`, `RBE_service=127.0.0.1:9092` (`bazel-remote` capped at 125 GiB) + optional `KERNEL_CACHE_DIR` / `GOMEMLIMIT=46GiB` + `TARGET_CPU_VARIANT := generic` (keeping real microarchitecture in `TARGET_CPU_VARIANT_RUNTIME`).

## 8. Verified Online Research (2026-12-24)

- **Newest official `OPD2305` firmware:** **OxygenOS `14.0.0.3101`** (IN/EU rollout, November 2026 Android security patch; `community.oneplus.com/thread/2256784963510730761`). Original Pad Go did **not** get OxygenOS 15 or 16 (those are Pad Go 2 / Pad Lite). Matches `stock-lock.json` in this repo.
- **Official OnePlus OSS kernel source EXISTS:** [`OnePlusOSS/android_kernel_oneplus_mt6789`](https://github.com/OnePlusOSS/android_kernel_oneplus_mt6789)
  - Branch `oneplus/mt6789_u_14.0.0_onepluspad_go` (synced through `OPD2304_14.0.0.809(EX01)` / `OPD2305_14.0.0.809(EX01)`, commit `a219842cac`, 2024-12-12 — behind `3101`, still the official GPL source base).
  - `arch/arm64/configs/gki_defconfig` already has **`CONFIG_PSI=y`**, `CONFIG_CGROUP_BPF=y`, `CONFIG_BPF_SYSCALL=y`, `CONFIG_BPF_JIT=y`, `CONFIG_BPF_JIT_ALWAYS_ON=y` (meets QPR2 `lmkd` PSI requirement!).
  - Branch `oneplus/mt6789_b_16.0_pad_lite` (2026-03-17, `OPD2480/OPD2481_16.0.3.501`) exists as a newer MT6789 OnePlus kernel reference (do not transplant donor blobs).
- **Existing `OPD2304` (LTE twin) bring-up workspace:** [`AmsterTram/opd2304-bringup`](https://github.com/AmsterTram/opd2304-bringup) — confirms `ro.product.device = OP5DA6L1`, `fastboot product = k6789v1_64`, `slot-count = 2`, `ro.boot.dynamic_partitions = true`, `ro.treble.enabled = true`.
- **Other MT6789 Android 17 / PixelOS 17 references (read-only pattern reference only, no donor blobs):**
  - [`riza220201/itel_rs4_PixelOS`](https://github.com/riza220201/itel_rs4_PixelOS) / `device_itel_S666LN` (note: uses 6.12 kernel + AIDL Bluetooth audio, not `5.10` + HIDL 2.1).
  - [`osquera/lineageos_unihertz_jellystar`](https://github.com/osquera/lineageos_unihertz_jellystar) (LineageOS 24.0 / A17 on MT6789).
  - [`iasnezhkov/android_device_ikko_mindone`](https://github.com/iasnezhkov/android_device_ikko_mindone) (A17 on MT6789 / 6.18 GKI).
- **No public official `OPD2305` device tree exists yet** — this repo is currently the only public `OPD2305` Android 17 porting repo on GitHub.

## 9. Read-only `adb` Evidence Checklist (for Laptop Session)

Before unlocking or flashing anything, collect exact live facts from the tablet into a dated local folder (never commit serial numbers):

```bash
adb devices
adb shell getprop > getprop-opd2305.txt
adb shell ls -l /dev/block/by-name > by-name.txt
adb shell cat /proc/mounts > proc-mounts.txt
adb shell cat /proc/partitions > proc-partitions.txt
adb shell getprop ro.build.display.id
adb shell getprop ro.build.fingerprint
adb shell getprop ro.product.device
adb shell getprop ro.boot.slot_suffix
adb shell getprop ro.boot.dynamic_partitions
adb shell uname -r
```

And in bootloader (`adb reboot bootloader`):

```bash
fastboot devices
fastboot getvar product
fastboot getvar current-slot
fastboot getvar slot-count
fastboot getvar is-userspace
fastboot getvar unlocked
```

Verify the exact firmware string (`OPD2305_14.0.0.3101` or newer) and keep the matching full official OTA (`payload.bin` extracted + SHA-256 verified) before any flashing.

## 10. Long-Term Roadmap: Linux ARM Tablet / Desktop / Dev Machine

The `OPD2305` hardware (Helio G99 / MT6789: 2×A76 + 6×A55, 8 GiB RAM, 11.35" 2408×1720 7:5 90 Hz display) is a strong fit for a portable ARM64 dev machine. Three realistic stages:

1. **Stage 1 — Immediate (zero kernel risk):** Run Arch/Debian/Ubuntu via Termux + `proot-distro` (plus VS Code/neovim/ssh/tmux/XFCE or Wayland viewer) to validate workflows right away.
2. **Stage 2 — Full-speed native containers (best daily-driver balance):** Build the official `OnePlusOSS` 5.10 kernel (or later MT6789 GKI 6.12/6.18 bring-up) with container options enabled (namespaces, cgroup v2, overlayfs, veth, SYSVIPC) for **Droidspaces** — real systemd + Docker while keeping Android's hardware drivers (Wi-Fi, display, AW883xx speakers, battery, suspend). *Note: keep any container/root kernel experiments on a separate branch/build from official PixelOS builds (PixelOS forbids rootkits in device/kernel trees).*
3. **Stage 3 — Native mainline Linux (experimental, active upstream momentum in late 2026):**
   - [`wolf109909/zinwa-q25-linux`](https://github.com/wolf109909/zinwa-q25-linux) already boots **mainline Linux 7.3.3 + Arch Linux ARM + Phosh** on MT6789 (with board DT + drivers ported from vendor 5.10).
   - Upstream `phone-devel` (Nov 2026) is actively merging MT6789 core bits (e.g., `soc: mediatek: pwrap: Add MT6789 support`).
   - [`iasnezhkov/android_device_ikko_mindone`](https://github.com/iasnezhkov/android_device_ikko_mindone) proves MT6789 also runs **Linux 6.18 GKI** with source-built Kleaf modules — a great intermediate stepping stone toward mainline DT + Panfrost!
   - Key `OPD2305`-specific pieces needed for mainline later: exact display panel DTS/init sequence (1720×2408 90 Hz), touch controller, AW883xx quad-speaker amp, MT6789 Wi-Fi/BT, charging/fuel gauge, and suspend/resume.



