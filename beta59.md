### Technician selection and completed scans
- Choose your technician before starting. Registered USBs use the selected Staff Hub technicians.
- After a full scan, reopen Job Setup to upload the existing results. Choose Run new scan to repeat diagnostics.

### Which download to use
- Windows installations and traditional portable copies use the installer or full PCAutoSpec-portable.zip as usual.
- USB-01 and USB-02 pilot kits only, one time on beta.57 or beta.58 with portable-updates.enabled and src/portable_updater.py present. Close PCAutoSpec and back up the entire folder privately. Save the attached updater.py over src/updater.py in PCAutoSpec Portable. Reopen, check for beta updates and install beta.59. Keep the USB connected through restart. The updater selects PCAutoSpec-USB.zip automatically. This small patch is not a standalone app.
- If the old updater already downloaded the full portable ZIP, close the app and move that beta.59 download out of the USB update cache before checking again.

### Recovery checklist
- Verify the backup opens before updating. Keep settings, registration files and logs private.
- Confirm beta.59, registration, technician selection and reuse of completed results after restart. Keep the previous working folder and updater backup for at least 30 days and longer for unresolved issues. Restore the previous app from the private backup if needed, preserving current settings and registration.
- Retain installation logs and downloads until verified. No cleanup or deletion is required.
