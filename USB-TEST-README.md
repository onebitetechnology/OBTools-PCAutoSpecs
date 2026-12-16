# PCAutoSpec USB update test

This is a one-time updater test for a prepared copy of PCAutoSpec 2.2.45-beta.57 Patch 14. It contains a small differential package. It is incomplete as a standalone app. Do not install it on other drives or merge it into main.

The test changes the displayed version to 2.2.45-beta.58 and restores the regular GitHub update feed. No feature changes are included.

- Before installation, verify the backup of the app folder, registration, settings and logs.
- Keep the drive connected until PCAutoSpec restarts. Verify the new version, registration name and settings.
- Check that the updater removed its extraction directory and launch script. Keep the log and downloaded ZIP for review.
- If necessary, close the app and restore the changed program files from the verified backup. Preserve the current local settings and registration.
