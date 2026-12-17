### GPU results
- The 30-second OpenCL core test uses a high-resolution timer and submits work before computing the expected result on the CPU. The target is 90–100% average GPU utilization. Actual load depends on hardware and drivers.
- The GPU panel and report show the average of available utilization samples during compute, excluding driver setup. A pass requires matching calculations and at least 10 valid readings averaging 90% or higher. **Low load** means the calculations matched but average utilization was below target. **Load unverified** means too few readings were available. Neither warning indicates a hardware fault.
- The beta.62 VRAM test, retry limit logic and thermal controls are unchanged.

### GPU + VRAM (optional)
- Select GPU + VRAM in Job Setup and monitor cooling. Allow about six minutes after regular checks. Stop GPU tests keeps the other results. Esc cancels the entire scan after confirmation.
- The 30-second OpenCL compute check uses the graphics driver and samples calculation results. The separate five-minute VRAM check verifies one matching Vulkan 1.1+ dedicated GPU. A matching temperature sensor is required. AutoSpec stops at 85°C GPU core or loss of temperature monitoring. This short check cannot establish long-term stability or memory junction temperature.
- No Python packages or Windows apps need installing. The verified [memtest_vulkan 0.5.0](https://github.com/GpuZelenograd/memtest_vulkan/releases/tag/v0.5.0) cache from beta.60 is reused. First use with no cache requires internet access and a writable app folder.
- See logs/vram-*/autospec-gpu.log for driver checks, tester output and exit details. AutoSpec retries an early initialization abort (68) once when NVIDIA reports enough free memory. The report identifies a reduced limit. Treat incomplete or unavailable results as untested.

### Update and recovery checklist
- Verify a private backup of the whole app folder before updating. Enable beta updates, check for updates and leave the drive connected through restart. USB kits automatically select PCAutoSpec-USB.zip. The small patch requires an existing kit.
- Only unmigrated beta.57/.58 pilot drives with portable-updates.enabled and src/portable_updater.py need the one-time updater.py replacement in src while closed. Other Windows copies use the installer or full portable archive.
- Confirm beta.63, registration, technician picker and ticket confirmation. Keep the previous working folder, rollback ZIP, downloads and logs for at least 30 days and until issues are resolved. Restore previous app files with AutoSpec closed, preserving settings, registration, logs and verified tool cache. No manual cleanup required.
