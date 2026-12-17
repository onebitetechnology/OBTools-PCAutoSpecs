### Optional VRAM test
- In Job Setup, select VRAM test (5 min) before Scan Only or Scan & Upload. The test runs after the other checks. Monitor cooling throughout. Stop VRAM test keeps the other results. Esc cancels the entire scan after confirmation.
- Requires a writable app folder, one dedicated GPU, a matching GPU core temperature sensor and a working Vulkan driver. AutoSpec stops at 85°C core or if it loses the reading. The temperature limit is a shop precaution. VRAM temperature and GPU core stability require separate checks.
- On first use AutoSpec downloads [memtest_vulkan 0.5.0](https://github.com/GpuZelenograd/memtest_vulkan/releases/tag/v0.5.0) from upstream. It checks SHA-256 `09e67704210762ae8d8ad70fe6d71275eefbe815cc2c0658cd5afc8e231d0df6` before each use. Keep the verified file under tools/memtest-vulkan-0.5.0 for offline use and logs/vram-* for diagnosis.
- The diagnostic report includes the outcome and available peak readings. Acknowledging the persistent GPU reminder only dismisses it.

### USB update and recovery checklist
- Back up the entire folder privately and verify it opens. On beta.59, enable beta updates and check for updates. Leave the USB connected through restart. Settings can retry a verified USB download after a failed installation.
- Only for unmigrated beta.57 or beta.58 pilot kits with portable-updates.enabled and src/portable_updater.py, close the app and replace src/updater.py with the attached updater.py once before checking. The updater selects PCAutoSpec-USB.zip automatically. This patch requires an existing USB kit. Other Windows installations use the installer or full portable ZIP.
- Verify beta.60, registration and technician selection. Keep the previous working folder, downloads, rollback ZIP and logs for at least 30 days and until outstanding issues are resolved. Restore previous app files with AutoSpec closed and preserve current settings, credentials, registration and logs. No manual cleanup required.
