# Vulkan wrapper

A layered Vulkan ICD for Android: it loads the real Vulkan driver (the
system one, or a custom one through libadrenotools) and adds the common Mesa
WSI on top, so X11 surfaces work in the emulator's X server.

Ported from the 25.0-based mesa-wrapper / GameNative wrapper to Mesa 26.2.4,
with all its vendor workarounds:

* Adreno (Qualcomm proprietary driver): line rasterization hidden and
  VK_KHR_pipeline_library faked for DXVK, shader float controls hidden,
  globalPriorityQuery off for clvk on 512.744+;
* Mali / MediaTek (ARM proprietary driver): VK_EXT_robustness2,
  dualSrcBlend and multiDrawIndirect faked for DXVK, calibrated timestamps
  and extended dynamic state 1/2 hidden, SPIR-V patches
  (`spirv_patcher.cpp`), RGBA8 surfaces by default;
* BCn textures for drivers without them (`wrapper_bcn.c`): old Adreno
  drivers (< 512.530), Mali, PowerVR, and Xclipse (Exynos) for the formats its
  driver lacks;
* PowerVR: swapchain AHardwareBuffers with CPU_READ_RARELY.

## BCn emulation

`WRAPPER_EMULATE_BCN` selects the mode:

| Value | Mode |
|---|---|
| `0` | off |
| `1` | report the BCn formats as supported, the driver decodes them (hardware that can, driver that doesn't say so) |
| `2` | decompress every BCn format on the CPU |
| `3` | auto (default): per format, native when the driver samples it, decompressed on the CPU otherwise; off on Turnip; mode 1 on the Qualcomm driver >= 512.530 when it hides textureCompressionBC, off when it has it |

Emulated images are created with an uncompressed format (RGBA8 for BC1-3/7,
R8 / RG8 for BC4 / BC5, RGBA16F for BC6H), their format properties are the
driver's for that format.  vkCmdCopyBufferToImage(2) decompresses the source
data into a staging buffer owned by the command buffer (released when it is
begun again, reset or freed).  The data is read when the copy is recorded, so
it must already be in the buffer then.  VK_EXT_host_image_copy is hidden while
formats are emulated.

## SPIR-V patches

On Mali: OpConstantComposite of spec-constant bool vectors becomes
OpSpecConstantComposite (`WRAPPER_NO_PATCH_OPCONSTCOMP=1` disables) and the
ClipDistance / CullDistance builtins are removed
(`WRAPPER_NO_REMOVE_CLIP_DISTANCE=1` disables).  On every driver the builtins
are also removed when the driver lacks shaderClipDistance / shaderCullDistance,
which the wrapper advertises regardless.  Only modules created with
vkCreateShaderModule are patched (not ones chained into pipeline stages).

## Build

CI: `.github/workflows/wrapper.yml` (GitHub Actions, manual run, push or a
`wrapper-*` tag for a release).  It calls `.github/wrapper/build.sh`, which
also works locally on x86_64 Linux:

```
./.github/wrapper/build.sh            # downloads NDK r27c + Termux packages
ANDROID_NDK_HOME=/path/to/ndk BUILD_TYPE=debugoptimized ./.github/wrapper/build.sh
```

Host packages: ninja, pkg-config, bison, flex, glslang, zstd, unzip, python3
with meson, mako, pyyaml, packaging.  The Termux sysroot is unpacked to
`/data/data/com.termux/files/usr` (needs sudo).

Results in `out/`:

* `wrapper.tzst` - drop-in driver package (`usr/lib/*.so` +
  `usr/share/vulkan/icd.d/wrapper_icd.aarch64.json`), same layout as the
  emulator's `graphics_driver/wrapper.tzst`;
* `libvulkan_wrapper.so` (stripped) and `libvulkan_wrapper.so.unstripped`.

Manual meson invocation:

```
meson setup build --cross-file <android cross file, with -D__TERMUX__> \
    -Dcpp_rtti=false -Dgbm=disabled -Dopengl=false -Dllvm=disabled \
    -Dshared-llvm=disabled -Dplatforms=x11 -Dgallium-drivers= \
    -Dxmlconfig=disabled -Dvulkan-drivers=wrapper
ninja -C build src/vulkan/wrapper/libvulkan_wrapper.so
```

The ICD manifest meson generates has an absolute `library_path`; the
emulator needs `wrapper_icd.aarch64.json` with a bare `libvulkan_wrapper.so`,
which `build.sh` writes.

`-Dvulkan-drivers=wrapper` turns on the Android stubs, the
`VK_USE_PLATFORM_ANDROID_KHR` and `VK_WSI_ANDROID_AHB` defines and pulls
libadrenotools as a subproject.  The adrenotools hook libraries
(`libmain_hook.so`, `libfile_redirect_hook.so`, `libgsl_alloc_hook.so`,
`libhook_impl.so`) and `libadrenotools.so` must be shipped next to
`libvulkan_wrapper.so`.

## WSI changes (VK_WSI_ANDROID_AHB)

The emulator's X server has no XFIXES and no xshmfence, and only imports
AHardwareBuffers:

* swapchain images are AHardwareBuffers (`WSI_IMAGE_TYPE_ANDROID`,
  `wsi_common_android.c`), passed to DRI3 PixmapFromBuffers with modifier
  1255 through a socketpair (`AHardwareBuffer_sendHandleToUnixSocket`, the
  server acks with one byte);
* idle fences are plain XSync fences;
* XFIXES is optional (damage regions are skipped without it);
* only one channel order is exposed (`WRAPPER_SURFACE_FORMAT`, R8G8B8A8 by default);
* `_MESA_DRV*` window properties instead of `_VARIABLE_REFRESH`.

The default path probes the requested format, flags, usage and dimensions for
AHB import. An unsuccessful compressed allocation or import retries with
ordinary buffers. If direct rendering is incompatible, the wrapper can rebuild
the entire swapchain with a blit before it sends any pixmaps to X11. Device
loss, host allocation failures and X11 errors stop creation. Automatic blit
requires an unprotected single layer, a graphics queue and compatible blit
formats. A successful import cannot detect a black frame or swapped colors.

For placed mapping, the wrapper intersects the requested memory backend with
the external handle types declared by a dedicated buffer or image. Untracked
or incompatible dedicated resources use native allocation and cannot use
emulated placed mapping. Explicit imports and exports remain with the driver.

Run `python3 src/vulkan/wrapper/tests/test_ahb_fallback.py` from the source
root for the host mock checks. Verify presentation, colors and resize on a
device with both manual modes and automatic fallback before release.

Direct AHB and UBWC query the buffer before creating one Vulkan image.
Blit uses a separate render target. The AHB descriptor lives in the swapchain.

## Vulkan trace and cache checks

Set `WRAPPER_TRACE=rendering,pipelines`, `WRAPPER_TRACE_LINES=300` and
`WRAPPER_LOG_FILE=stderr` to capture selected Vulkan calls. Trace works
independently of `WRAPPER_LOG_LEVEL`. The process shares one line budget
across devices and threads. Restart to reset the budget.

The pipeline cache checks the payload hash even when its size stays constant.
An invalid file is ignored. If the driver rejects saved data, the wrapper
retries with an empty cache. Failed saves remain pending. A launcher request
is acknowledged only after a successful save pass. Run
`python3 src/vulkan/wrapper/tests/test_trace_cache.py` for the host checks.

### Diagnostics and cache limits

`WRAPPER_LOG_EXTENSIONS=1` writes the underlying device name, raw driver
version, Vulkan API version and each device extension with its revision before
the wrapper adds aliases, filters names or applies identity overrides.
These entries and the history dump use `WRAPPER_LOG_FILE` independently
of the live trace limit. Use a writable path or `stderr`.

`WRAPPER_TRACE=pipelines` records graphics stage masks, render pass,
subpass, topology, MSAA, up to eight dynamic color formats, depth and stencil
formats, compute handles, batch sizes, result codes and elapsed microseconds.
Unavailable formats use zero. A traditional render pass is identified by its
handle. `WRAPPER_TRACE=rendering` includes the dynamic rendering area.

`WRAPPER_TRACE_HISTORY=1` retains both categories even with live trace off.
On VK_ERROR_DEVICE_LOST the wrapper dumps the most recent events in order
and clears the ring. It observes queue submits, generated driver calls
(including waits), pipeline creation, image creation and memory allocation.
History is shared by devices in a process. It cannot catch a process kill,
a hard hang or a driver crash that never returns a result.

Decoded BCn textures use a separate `wrapper-bcn-v1` directory under
`WRAPPER_CACHE_PATH`. The cache key includes the source blocks, format and
dimensions. Reads validate the length and checksum. Writers skip on contention
or insufficient free space and replace files by rename. The size limit covers
committed file lengths. Oldest files are evicted in batches on writes.
Old flat cache files are left untouched and do not count toward the limit.

Run `python3 src/vulkan/wrapper/tests/test_stage1.py` from the source root
for host checks of extension selection, history, pipeline trace and BCn storage.

## Experimental Maintenance5 and Maintenance6 translation

Both switches default to off. This compatibility path targets DXVK and
vkd3d-proton on the proprietary Qualcomm Vulkan 1.3 driver. It checks the
real driver before any identity override. Turnip, Vulkan 1.4 drivers and
other engines retain their original dispatch. A native extension takes
precedence over translation, even when both switches are set. The extension
blacklist still applies. Restart the application after changing settings.

For DXVK 2.7 start with `WRAPPER_EMULATE_MAINTENANCE5=1`. For DXVK 3 or
vkd3d-proton 3.2 enable both switches if the corresponding extensions
are missing. Use `WRAPPER_LOG_EXTENSIONS=1`, `WRAPPER_LOG_LEVEL=info` and
`WRAPPER_LOG_FILE=stderr` to compare the native list with the active
device translation. To disable, unset both switches or set them to zero.

* Maintenance5 requires dynamic rendering support. Buffer usage and pipeline
  creation flags are translated to the older 32-bit fields. Unsupported
  high bits fail creation. Inline shader modules are created temporarily
  and released after the batch. Layout queries use a transient image if
  needed. Render area granularity is conservatively reported as 1 by 1.
* Maintenance6 maps descriptor and push commands to the original commands
  by bind point. Push descriptors and descriptor buffers still require
  the corresponding driver extensions. Bind status is returned per resource,
  grouping disjoint planes belonging to one image. Enabling the feature
  allocates a zeroed 4 MiB index buffer per device. Unsupported dynamic
  pipeline layouts or failure to allocate that buffer fail device creation.
* This is a D3D compatibility subset. It does not upgrade the driver to
  Vulkan 1.4 or add missing formats, new rasterization rules or full
  robustness semantics. Legacy direct indexed draws are clipped to the
  bound range, including the zero buffer capacity. Indirect draws cannot
  enforce a smaller byte range on a legacy index binding. Large or
  out-of-range draws can render differently. Test on hardware before
  using the switches in a game profile.

Run `python3 src/vulkan/wrapper/tests/test_maintenance.py` from the source
root for the host dispatch tests. Set `SANITIZE=1` for ASan and UBSan.
On a device, test the same scene with each switch separately and together.
Check startup, indexed geometry, textures, resize, a second launch with a
warm pipeline cache and any Device Lost report. Compare with native Turnip.

## Environment variables

| Variable | Meaning |
|---|---|
| `ADRENOTOOLS_DRIVER_PATH`, `ADRENOTOOLS_DRIVER_NAME`, `ADRENOTOOLS_HOOKS_PATH`, `ADRENOTOOLS_REDIRECT_DIR` | custom driver loading |
| `WRAPPER_SURFACE_FORMAT` | `rgba8` (default) or `bgra8` to match the emulator. Use `auto` only if the host accepts both orders. It prefers RGBA and checks BGRA when the RGBA import query reports unsupported format |
| `WRAPPER_AHB_UBWC` | `1`: allocate the R8G8B8A8 swapchain images UBWC compressed (Qualcomm gralloc). Only with the proprietary Adreno driver and `rgba8`; ignored otherwise (default: off) |
| `WRAPPER_BLIT` | `auto` (default) tries direct rendering first. `0` keeps direct rendering without the probe or blit fallback. `1` or `MESA_VK_WSI_DEBUG=blit` forces the original blit path |
| `WRAPPER_WSI_LOG` | `1` logs image extent, format, usage, mode and image count during swapchain creation |
| `MESA_VK_WSI_NO_RENDER_WAIT=1` | X11 WSI: don't wait for the render fence in the present thread before PresentPixmap (upstream behaviour; frames may reach the compositor unfinished) |
| `WRAPPER_MAX_IMAGE_COUNT` | pin the swapchain length |
| `WRAPPER_DISABLE_PLACED` | don't emulate VK_EXT_map_memory_placed |
| `WRAPPER_RESOURCE_TYPE` | `auto`, `dmabuf`, `ahb`, `opaque`: backing of placed allocations |
| `WRAPPER_DMAHEAP_CACHED` | use the cached dma-buf heap |
| `WRAPPER_DISABLE_PRESENT_WAIT` | hide VK_KHR_present_wait(2) |
| `WRAPPER_EXTENSION_BLACKLIST` | comma separated device extensions to hide |
| `WRAPPER_VENDOR_ID`, `WRAPPER_DEVICE_ID` | spoof vendorID / deviceID (decimal or `0x` hex; unset/0 = real value) |
| `WRAPPER_DEVICE_NAME` | spoof deviceName as is (default: `Wrapper(<real name>)`) |
| `WRAPPER_DRIVER_ID` | spoof `VkDriverId` (e.g. `4` = NVIDIA_PROPRIETARY) in VkPhysicalDeviceDriverProperties and VkPhysicalDeviceVulkan12Properties. Note: DXVK / vkd3d-proton select driver specific paths from it |
| `WRAPPER_DRIVER_NAME`, `WRAPPER_DRIVER_INFO` | spoof driverName / driverInfo in both structs (default: `Wrapper driver` / the driver version) |
| `WRAPPER_DRIVER_VERSION` | spoof driverVersion: a raw number, or a dotted version encoded for the reported vendor (NVIDIA 10.8.8.6 bits, `VK_MAKE_VERSION` layout otherwise); a dotted value is also the default driverInfo |
| `WRAPPER_VK_VERSION` | spoof apiVersion (`1.3.280`) |
| `WRAPPER_VMEM_MAX_SIZE` | size (MiB) reported for the first device-local heap; lowering always applies. With Turnip it can't raise the heap (Turnip refuses allocations past its own one), with other drivers it can, up to the larger of the driver's heap and Mesa's GPU heap share of the physical memory (75% above 4 GiB) |
| `WRAPPER_MEMORY_BUDGET_MODE` | `off` (default): keep the native `VK_EXT_memory_budget` values unchanged; `proportional`: scale `heapBudget` and `heapUsage` by the old/new heap ratio when lowering it; `emulated`: replace the native budget with the emulated one on any driver |
| `WRAPPER_MEMORY_BUDGET_RESERVE` | memory (MiB) kept out of the emulated budget for the system, default 1024 |
| `WRAPPER_SUBGROUP_OPS` | `1`/`0`: report or hide the driver's subgroup operations (default: reported on Adreno — Turnip and the Qualcomm driver — hidden elsewhere) |
| `WRAPPER_SAFE_CREATE_DEVICE` | retry vkCreateDevice with a minimal pNext, retaining WSI timeline and aliased robustness2 features when needed (default on) |
| `WRAPPER_DEVICE_FAULT` | enable VK_EXT_device_fault reports on device loss |
| `WRAPPER_EMULATE_BCN` | BCn mode, see above (default 3) |
| `WRAPPER_EMULATE_MAINTENANCE5` | 1 enables experimental Maintenance5 translation when missing on Qualcomm Vulkan 1.3, default 0 |
| `WRAPPER_EMULATE_MAINTENANCE6` | 1 enables experimental Maintenance6 translation when missing on Qualcomm Vulkan 1.3, default 0 |
| `WRAPPER_EMULATE_LOAD_STORE_OP_NONE` | default on. Offer KHR through native EXT when KHR is missing. Set to 0 to disable the alias. Native KHR always takes precedence |
| `WRAPPER_LOG_EXTENSIONS` | 1 logs real device extensions at initialization, default off |
| `WRAPPER_TRACE_HISTORY` | 1 enables an in-memory Device Lost history, default off |
| `WRAPPER_TRACE_HISTORY_SIZE` | events retained per process, default 128, maximum 1024, zero disables |
| `WRAPPER_BCN_CACHE_MB` | decoded texture cache limit in MiB, default 1024, zero disables |
| `WRAPPER_BCN_CACHE_MIN_FREE_MB` | free space reserved on writes in MiB, default 2048 |
| `WRAPPER_USE_BCN_CACHE` | keep decompressed textures in `WRAPPER_CACHE_PATH` |
| `WRAPPER_CACHE_PATH` | directory of the BCn cache |
| `WRAPPER_PIPELINE_CACHE` | persistent `VkPipelineCache` (the proprietary Qualcomm driver keeps no shader cache of its own, so games recompile shaders at every start). `0` off (default), `1` on. Only the proprietary Qualcomm driver gets the cache; on any other driver (Turnip has the Mesa shader cache) it stays off. Needs `WRAPPER_PIPELINE_CACHE_PATH` or `WRAPPER_CACHE_PATH` |
| `WRAPPER_PIPELINE_CACHE_PATH` | directory of the pipeline cache files (default: `WRAPPER_CACHE_PATH`) |
| `WRAPPER_CACHE_KEY` | name of the cache files (default: the executable name); set it per game when several share one executable, e.g. under Wine |
| `WRAPPER_PIPELINE_CACHE_SAVE_DELAY` | seconds without a new pipeline before the cache is saved (fractions are fine, min 0.1), default 10 |
| `WRAPPER_PIPELINE_CACHE_SAVE_INTERVAL` | least seconds between two saves, default 120 (the first save isn't held back). A save of a big cache stalls pipeline creation for seconds, so it must be rare |
| `WRAPPER_PIPELINE_CACHE_SAVE_FORCE` | save at least this often (seconds) while pipelines keep coming, default 600 |
| `WRAPPER_PIPELINE_CACHE_SAVE` | `exit`: save only when the device is destroyed or the process exits through `exit()` (no stalls while playing, but nothing is kept if the process is killed); default: also while running |
| `WRAPPER_PIPELINE_CACHE_REQUEST` | path of a file the launcher writes a token into to ask for a save right now (the game is about to be killed); the wrapper answers with the same token in `<path>.done` and keeps `<path>.alive.<pid>` while it listens |
| `WRAPPER_PIPELINE_CACHE_MAX_SIZE` | size limit (MiB) of the cache file, default 512. A bigger cache isn't saved, and a file already over the limit is ignored. The cache can't be trimmed (the driver's data is one opaque blob), so this is a ceiling; lower it to see whether a huge cache is what makes a game hitch |
| `WRAPPER_PIPELINE_CACHE_IMPLICIT` | `0` turns the persistent cache off altogether. One cache of the wrapper's own is used for pipelines created without a `VkPipelineCache` and for ones created with an empty application cache (vkd3d-proton makes one per pipeline); application caches with real data are left alone. Default on |
| `WRAPPER_NO_BCN_THREAD` | decompress on the calling thread only |
| `WRAPPER_MARK_BCN` | fill emulated textures with a per format color (debug) |
| `WRAPPER_NO_PATCH_OPCONSTCOMP` | Mali: skip the OpSpecConstantComposite patch |
| `WRAPPER_NO_REMOVE_CLIP_DISTANCE` | Mali: keep ClipDistance / CullDistance |
| `WRAPPER_LOG_LEVEL` | `info,error,shader,validation,bcn,apidump` |
| `WRAPPER_TRACE` | off by default. Use `rendering` for command buffers, draws, dispatch, images, allocations and submits, `pipelines` for graphics and compute pipeline creation, or `1` / `all` for both |
| `WRAPPER_TRACE_LINES` | maximum trace lines per process, default 300, capped at 100000. Zero disables tracing |
| `WRAPPER_LOG_FILE` | log file path, or `stdout` / `stderr` |
| `WRAPPER_LAYER_PATH` | where the validation / api_dump layers are |
