# Implementation checklist

| Phase | Status |
| --- | --- |
| 1. Foundation | Implemented and tested on native Apple Silicon macOS. |
| 2. Media production | Real Kokoro and FFmpeg sample plus MP4, captions, metadata, rights and QA exports. |
| 3. Trend discovery | Live feeds tested. YouTube reference and regional endpoints implemented with mocked verification. Semantic embeddings and complete provider coverage are pending. |
| 4. Research and media rights | Corroboration, claim records, rights registry, operator imports, and automated scene search with subject-matched, license-checked media from Wikimedia Commons and Pixabay. Each selected photo or clip is checked against the scene by a local vision model before use. Pexels has no key in this workspace, so its live calls are unverified. |
| 5. Automated production | Persistent workflow, render and media gates, plus dry-run queue verification. The Mars sample renders from three licensed Commons photos and one Pixabay clip, and passes every quality check. A live Roman Space Telescope draft was stopped by the editorial gate after revision. A successful live-topic run remains unverified. |
| 6. YouTube integration | Desktop OAuth PKCE, keyring, resumable private upload, reconciliation, and scheduling code. Live testing is pending account credentials and explicit private-test approval. |
| 7. Dashboard | Connected React dashboard with desktop and mobile browser verification. |
| 8. Daily autopilot | Persistent recurrence, rolling inventory, local pause, UTC/IANA scheduling and quota controls. Live routine requires an eligible channel and project. |
| 9. Analytics and learning | YouTube report client, near-24-hour and seven-day snapshots, bounded category adjustments and exploratory scheduling. Requires live channel verification. |
| 10. Final testing | Native build, tests, sample and browser captures. External integrations and remaining advanced scope are detailed in the verification report. |

[Verification report](docs/verification.md)
