# OnePlus Pad Go Wi-Fi · OPD2305

Target PixelOS Android 17 QPR2 from [the official source manifest](https://github.com/PixelOS-AOSP/android_manifest/tree/9a1763be2da6f2763fefac2f0d6e9d381bedbcb8), using hardware support from the verified OPD2305 OxygenOS 3101 firmware. This independent port has no official device status. No ROM has been built or booted. Keep downstream changes focused on tablet hardware, smooth frame delivery and power use. Use no community ROM binaries or donor firmware.

## Build and test

On Linux x86-64 with Python 3.11+, make, curl, unzip and bash, run `make test`, `make overlay` and `make compat` (requires xmllint). These are the public CI checks. They fetch pinned Google SDK tools and selected PixelOS source files, compile an unsigned resource overlay and check its resource names and types. Runtime overlay precedence is untested.

Run `make audit` with the private stock bundle in `local/stock` and unpacked files in `local/tree`. On a fresh checkout run `bash scripts/prepare.sh` once with the verified stock bundle, including SHA256SUMS, layout.txt and tools/usr/bin/fsck.erofs, plus debugfs on the host. Never repack these inspection trees as their filesystem metadata is incomplete.

[Source pins](upstream.json) cover the audit inputs. For a future full build use the official manifest branch `seventeen-qpr2` and the upstream Wi-Fi tablet product config `vendor/custom/config/common_full_tablet_wifionly.mk`. Capture a revision-pinned repo manifest after sync. The current pins do not freeze every upstream project. A working device tree, HAL integration and signed update path are still needed.

## Compatibility findings

See the [audit](reference.json) and [stock hashes](stock-lock.json). A successful audit means the inputs were checked. It does not mean Android boots.

* Vendor targets FCM 6. The Android 17 framework matrices start at 7. The manifest still references VNDK 31 and the policy tree contains a 31.0 mapping. Packaging and compatibility are unverified.
* The main vendor manifest lists Bluetooth audio HIDL 2.1 while the level 7 framework matrix lists AIDL. The expanded [device compatibility experiment](compat/README.md) also checks version ranges in common fragments. SKU selection, interface instances and runtime registration remain unverified. Run full checkvintf against assembled target files with kernel and SKU data. Review Bluetooth audio provider support before changing any declarations. Keep VINTF enforcement enabled.
* Use the official tablet defaults and avoid importing a phone package set. Retain stock thermal limits and validate actual frame times. No candidate performance data exists yet.

- Keep boot, vendor_boot, dtbo, vendor, odm and the kernel modules matched to 3101. Verify my_product mounts and property loading. Do not install 2901 images or overwrite device-specific calibration.
- Display uses 1720 × 2408, 90 Hz peak, stock default rate value 0 and the empty cutout from the tablet my_product overlay. The ODM overlay instead describes a cutout. Validate actual cutout, adaptive switching and light sensor response. Check the built system_ext for brightness configuration. Porting the brightness curve requires verifying units and sensor calibration.
- Audio depends on the AW883xx kernel driver, firmware, left/right limiter files, Dolby DAP effects and the ODM service. Preserve the amplifier limits. Test rotation, channel balance, Bluetooth, sleep and video sync. Stock files alone do not ensure Dolby processing works.
- Retain the stock Widevine service and secure hardware path. Check actual Netflix resolution, certification and Play Integrity on hardware. Google services being present does not establish any of these. See [Google's integrity criteria](https://developer.android.com/google/play/integrity/verdicts).
- Custom updates need reproducible target-files archives, private release keys kept away from PR jobs, matching recovery and update_engine, rollback and snapshot-merge tests. Start with full signed packages, then test incremental updates against the exact previous build. Never apply OxygenOS deltas to a modified system. See [AOSP OTA tooling](https://source.android.com/docs/core/ota/tools).

## Performance protocol

Start with a Wi-Fi tablet product and omit optional phone apps, live wallpapers and AI wallpaper tools from a future build. Keep telephony framework dependencies until verified. Retain MediaTek thermal policies, Power HAL and task profiles. Avoid permanent CPU/GPU boosts, forced 90 Hz, background process limits and arbitrary heap edits. OxygenOS has a launcher-specific GPU minimum rule for com.android.launcher. Measure first before considering a scoped change.

Use identical brightness, power mode, refresh and animation scales, same app versions and settled background activity. Record battery temperature and charging state. Warm up, then run three 60-second samples per scenario on each OS. Scroll the same Settings list, transition between home and recents, and switch between split-screen apps. For each active process run `python scripts/frames.py SERIAL PACKAGE --seconds 60` while performing the gestures. Resolve the active home package for each OS. Compare median jank percentage and p95/p99 frame buckets across runs. Repeat low-sample cases. Use Perfetto FrameTimeline for compositor and transition stalls that gfxinfo misses. Repeat after 15 minutes of use and compare standby drain overnight. A speed win requires fewer missed frames without worse sustained responsiveness, speaker safety, heat or standby.

## Official PixelOS references

Read-only trees are under local/refs. No donor binaries or board values were transplanted.

- [Realme salaa, MT6785](https://github.com/PixelOS-Devices/android_device_realme_salaa/tree/86c73ce22a5c830df08f64846b5acabc1c9d68ea) provides Android 16 MediaTek dependencies, audio blob handling and OPlus integration.
- [Realme nemo, MT6785](https://github.com/PixelOS-Devices/android_device_realme_nemo/tree/a8b27ca800c963f36c655d089b8ca4b3f2f47756) provides newer MediaTek platform configuration.
- [Motorola cancunf, MT6855](https://github.com/PixelOS-Devices/android_device_motorola_cancunf/tree/851cbcfc00939e1263a9ed07407d0bb7fb806248) illustrates Virtual A/B and OTA partition selection.
- [OnePlus Pad 2](https://github.com/PixelOS-Devices/android_device_oneplus_caihong/tree/55bacb4e89032c0f1319d551ab984f925be100f2) provides Wi-Fi tablet product configuration and the GMS communications exclusion. Its Qualcomm board is unrelated.

## Public build pipeline

[Actions](https://github.com/Siddhj2206/pad-go/actions/workflows/check.yml) runs four independent jobs with read-only repository access. A failure in one leaves the others running. Pushes to main and manual runs retain the unsigned APK, SHA-256 and decoded resources for seven days. PRs run the same checks without uploading outputs. No stock archive, device data, private keys or downstream ROM binary is needed.

* Run `bash scripts/check_overlay.sh` for a clean double compilation, byte comparison, SDK/manifest checks and verification of all resource values. CI caches only the SDK jar by the digest of its setup script and verifies the jar after restore.
* Run `make test` and `python3 -m scripts.kernel_matrix` for the compatibility job. The pinned PixelOS kernel preprocessing tool generates the S and T 5.10 conditional fragments. Each XML file is checked against the Android 17 schema, then compared to the source conditions. Final assembly with assemble_vintf and the full checkvintf test require Android host tools and target inputs.
* Set the manual measure input to benchmark disk reclamation on a disposable hosted VM. The [initial run](https://github.com/Siddhj2206/pad-go/actions/runs/50994030266) measured 4 CPUs, 15 GiB RAM and 84.8 GiB available before cleanup, 106.0 GiB after. Reclamation cost about 82 seconds. These numbers vary with runner image and hardware.

Use disk reclamation only for jobs with a measured need. A normal [Android source build](https://source.android.com/docs/setup/start/requirements) exceeds this runner's resources. Parallel jobs have separate disks and memory. For a full build, keep a persistent source tree and Soong output directory on a suitable build host. Only consider remote artifact caching for independently reproducible components once measurements justify it. Keep release signing separate.

### Android 17 component builds

The [first linked framework run](https://github.com/Siddhj2206/pad-go/actions/runs/50997031225) finished in 32 seconds. The resource step took 18.46 seconds. Both APK hashes matched the local build. These are standalone probes with a fixed flag profile. A Soong product build must supply the actual release flags and product overlays.

* Run `bash scripts/framework_resources.sh` with recent Git, JDK 17+, curl and unzip. The job fetches selected blobs, compiles 11,232 framework and 2,204 SystemUI inputs in batches, builds the AOSP Monet generator, links framework-res.apk and checks the display overlay's five names and types against it. SystemUI code and its final APK remain unbuilt. AAPT2 drops six strings without defaults. Inspect product translations before shipping. Local outputs are under out/resources. CI logs hashes and discards these APKs.
* On a fresh checkout run `bash scripts/policy_sources.sh` once, then `bash scripts/policy_tools.sh` and `bash scripts/platform_policy.sh` with GCC, make, flex, bison, m4 and Python. CI retains the standalone platform policy and composed 31.0 mappings for seven days on main and manual runs. The [first policy run](https://github.com/Siddhj2206/pad-go/actions/runs/50995618537) produced four files identical to the local outputs.

### Local SELinux blocker

With the stock tree prepared, run `bash scripts/check_vendor_policy.sh`. This strict partial link currently fails. PixelOS assigns proc_dirty to /proc/sys/vm/dirty_writeback_centisecs while 3101 vendor assigns proc_vm_dirty. The full mapping chain leaves this conflict intact. Review vendor_init access and platform consumers before choosing a single label. Keep enforcement and neverallow checks enabled.

A diagnostic copy omitting the conflicting platform label exposed additional neverallow failures. The stock policy control also fails strict recompilation, so the raw failure count cannot measure regressions. This probe omits target system_ext and product policy. A complete target build and hardware validation are still required.
