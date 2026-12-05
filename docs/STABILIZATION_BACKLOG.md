# Kayi Arena — Remaining Stabilization Backlog

The following items remain deferred from the stabilization closeout and should be tracked before or alongside future releases:

1. **Media Maintenance & Artwork Restoration:**
   - Complete `reconcile_owner_artwork_replacements` checksum and provenance restoration across restarts.
   - Add media-job cancellation race protection (`_save_media_job` checking `cancelled` before overwriting).

2. **Import & Startup Reconciliation:**
   - Consolidate legacy `import_studio_bundle` naming into generic catalogue imports.

3. **Health Center & Post-Deployment Summary:**
   - Implement automatic post-deployment owner DM health summary using `run_health_checks`.
   - Extend `run_health_checks` with published dataset integrity, evaluation completeness, and description coverage checks.
