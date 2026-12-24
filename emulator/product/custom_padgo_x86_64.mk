# Goldfish only. No physical OPD2305 partitions or boot targets.
BOARD_EMULATOR_DYNAMIC_PARTITIONS_SIZE := 6442450944
# Goldfish selects Google mainline prebuilts unavailable in the public manifest.
PRODUCT_MODULE_BUILD_FROM_SOURCE := true
TARGET_SCREEN_WIDTH := 1720
TARGET_SCREEN_HEIGHT := 2408
TARGET_FACE_UNLOCK_SUPPORTED := false
TARGET_CALL_RECORDING_SUPPORTED := false
$(call inherit-product, device/generic/goldfish/64bitonly/product/sdk_tablet_x86_64.mk)
$(call inherit-product, vendor/custom/config/common_full_tablet_wifionly.mk)
PRODUCT_PACKAGES += PadGoDisplayOverlay
PRODUCT_NAME := custom_padgo_x86_64
PRODUCT_DEVICE := emu64x
PRODUCT_MODEL := Pad Go Emulator
PRODUCT_CHARACTERISTICS := nosdcard,tablet

# PixelOS Google replacements installed in Goldfish's generic system partition.
# Keep the product boundary enforced for every other output.
PRODUCT_ARTIFACT_PATH_REQUIREMENT_ALLOWED_LIST += \
    system/apex/com.google.android.extservices.apex \
    system/app/GoogleExtShared/GoogleExtShared.apk \
    system/app/GooglePrintRecommendationService/GooglePrintRecommendationService.apk \
    system/etc/permissions/privapp-permissions-google.xml \
    system/lib64/libtensorflowlite_jni.so \
    system/priv-app/DocumentsUIGoogle/DocumentsUIGoogle.apk \
    system/priv-app/TagGoogle/TagGoogle.apk
