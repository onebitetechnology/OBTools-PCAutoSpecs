### Job Setup
Choose your technician and device. Type a ticket number and press Enter or click Confirm Ticket. After confirmation, choose Scan Only to review the results or Scan & Upload to send them automatically. Editing the ticket clears confirmation. A completed scan can still be uploaded without repeating the tests.

### GPU + VRAM (optional)
- Select GPU + VRAM in Job Setup and monitor cooling. Allow about six minutes after regular checks. Stop GPU tests keeps the other results. Esc cancels the entire scan after confirmation.
- The 20-second OpenCL compute check uses the graphics driver and samples calculation results. The separate five-minute VRAM check verifies one matching Vulkan 1.1+ dedicated GPU. A matching temperature sensor is required. AutoSpec stops at 85°C GPU core or loss of temperature monitoring. This short check cannot establish long-term stability or memory junction temperature.
- No Python packages or Windows apps need installing. The verified [memtest_vulkan 0.5.0](https://github.com/GpuZelenograd/memtest_vulkan/releases/tag/v0.5.0) cache from beta.60 is reused. First use with no cache requires internet access and a writable app folder.
- See logs/vram-*/autospec-gpu.log for driver checks, tester output and exit details. AutoSpec retries an early initialization abort (68) once when NVIDIA reports enough free memory. The report identifies a reduced limit. Treat incomplete or unavailable results as untested.

### Update and recovery checklist
- Verify a private backup of the whole app folder before updating. Enable beta updates, check for updates and leave the drive connected through restart. USB kits automatically select PCAutoSpec-USB.zip. The small patch requires an existing kit.
- Only unmigrated beta.57/.58 pilot drives with portable-updates.enabled and src/portable_updater.py need the one-time updater.py replacement in src while closed. Other Windows copies use the installer or full portable archive.
- Confirm beta.61, registration, technician picker and ticket confirmation. Keep the previous working folder, rollback ZIP, downloads and logs for at least 30 days and until issues are resolved. Restore previous app files with AutoSpec closed, preserving settings, registration, logs and verified tool cache. No manual cleanup required.
