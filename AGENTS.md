# Photos project instructions

- Read `docs/acceptance.md` before describing any feature as production-ready.
- Never modify or move Portal Clock/Downloads source media. Use ignored local copies.
- Keep personal media, derived images, databases, credentials, screenshots, traces, signing keys, and backups out of Git.
- Keep the implementation independent of Immich. Review dependency/media-tool licensing before distribution.
- No server deployment, real-media adoption, signing, device installation, registration, or publication without explicit approval.
- Use disposable directories/databases for tests; do not reset a user's library to make a test pass.
- Test byte integrity, restart recovery, complete resource sets, storage reserves, and authorization—not just happy-path browsing.
- Default import is copy-only. Moving requires a verified safety copy and same-filesystem validation.
- Phone deletion never propagates to the server. Server tombstones suppress automatic re-upload.
- Independent-backup status must not be inferred from an upload acknowledgment.
- Use the shared Huckaby Apps publisher for future Android releases, never a per-app server helper.

Useful checks:

```sh
cargo test
cargo test --test media -- --ignored
cargo fmt --check
cargo clippy --all-targets -- -D warnings
npm test --prefix web
npm run build --prefix web
npm run test:e2e --prefix web
python3 -m unittest discover -s scripts -p 'test_*.py'
```

The private media test requires local `demo-media/` and FFmpeg 8+. Browser E2E tests use a disposable server/database and require Chrome. See `README.md` for native builds.
