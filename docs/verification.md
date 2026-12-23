# Verification report

## Environment

The development Mac is Apple Silicon (arm64), macOS 26.6.2, with eight CPU cores and 8 GB RAM. The workspace had about 17 GiB free before dependency installation. The app uses Python 3.12, SQLite with Alembic migrations, Node, React and Tailwind. Local FFmpeg supports VideoToolbox and libx264. Kokoro and the quantized Ollama model were downloaded and exercised locally. Setup completed on this Mac with the optional clipping dependencies.

## Verified locally

- The dashboard runs on loopback in Dry Run with a working FFmpeg render path, scene editor, production queue, library, rights records, Settings, and job history.
- The final live refresh yielded 127 ranked candidates. Eight configured feeds returned data, including Google Trends and Google News RSS. Provider statuses report errors independently of successful feeds. The list is fetched data, with score inputs and observed or estimated engagement labeled.
- The included original sample rendered with Kokoro narration, original diagrams, and burned-in captions. FFprobe confirmed 1080×1920, H.264, AAC, yuv420p, 30 FPS and 27.1 seconds. The quality report contains the checks performed. The Homebrew FFmpeg fallback also produced a passing render without libass. A separate render verified a landscape asset with background blur and styled captions.
- The optional faster-whisper clip analyzer exported a 26.7-second segment from the original sample with word timestamps. This used program-generated source media and a temporary rights registry.
- Captions cover the whole video. The caption images are rendered to a short alpha video before the overlay. Without that step, FFmpeg dropped the captions of the final scene when the main video came from a concat list, and the last seconds played without subtitles.
- 42 automated tests passed. Coverage includes migrations, SQLite persistence, trend caching, deduplication, scoring, source rights, structured LLM responses, captions, cue timing, end-to-end rendering, upload deduplication, OAuth state and refresh, DST, pause, transient retries, restart recovery, quota accounting, and budget limits.
- Chrome at 1440×900 and 390×844 exercised the live dashboard. The checks included keyboard skip and search, playing the rendered MP4, inspecting a real trend, checking credential-dependent controls, retrying an API error, and verifying the mobile navigation layout. Overview returned zero violations for the selected WCAG axe rules. [Desktop capture](ui-checks/desktop.png) · [Mobile capture](ui-checks/mobile.png)

## Engagement cut

The second cut of the Mars sample starts with an original ImageGen simulation and a short headline. It follows with diagrams of dust scattering, the color near the Sun versus the wider Martian sky, and an Earth-to-Mars comparison. The editor displays the duration of the first spoken sentence and the first scene change. Caption breaks favor clause boundaries. Both samples remain local exports.

## Dashboard workflow update

A browser test on an isolated copy of the studio verified the setup checklist, opening an existing blocked draft from Trends, saving and restoring a revision, seeking within the rendered video, and comparing two locally rendered hook previews. The test also verified grouped media rights, the calendar's Dry Run setup message, video byte-range playback, and desktop and mobile layouts. The appearance of schedule and performance data was implemented against the existing YouTube records. Live Google integration remains dependent on channel authorization.

## Live topic production

The live Roman Space Telescope topic reached Ollama with five source records. The pipeline retried invalid drafts and performed a second editorial pass. The final draft still included an unsupported claim and a disputed launch date. The job stopped before rendering and retained its draft, sources and quality report in the editor. The included Mars sample verifies the complete local production path with pre-vetted text. A fully generated, publishable Short from a live trend has yet to pass end-to-end verification.

## External verification still required

- YouTube Data discovery, authorized OAuth, private upload, public scheduler, and Analytics API behavior still need live account verification. Tests mock Google. There were no account credentials in the workspace, and the private upload test requires explicit channel authorization. There were zero YouTube uploads.
- OpenAI is implemented as an optional, budget-gated provider. Its live API was not called.
- Docker and the optional launchd service were not activated. The deployed and tested path is the native macOS process.

## Remaining production scope

- The renderer implements original schematic visuals, local speech, visual crops, timed phrase captions, and licensed audio. Studio settings expose caption font, size, emphasis and background. Karaoke, transitions beyond cuts, and a full picture-in-picture workflow are still pending. The clip analyzer is a local heuristic and does not provide semantic topic chapters or a full clipping SaaS feature set.
- Automatic acquisition is narrow. Commons supports specific licenses and still images, and other authorized repositories are supported through operator-imported assets. There are no dedicated automated NASA, Pexels, Pixabay, or authenticated Reddit adapters. Public RSS URLs can be configured as available.
- Corroboration uses accessible text, Crossref and a model review. Feed topic matching and scoring use lexical and freshness heuristics. They do not implement embeddings, channel-size normalization, or independent human fact-checking. There is no guarantee of growth, eligibility, or monetization.
- Single-channel execution and one worker were tested. Multiple channel profiles are present in the schema, with a single-profile UI and queue. PostgreSQL deployment, remote multi-user access, large-scale concurrency, and full external operations have not been tested.

## Photo and video only render gate (2026-12-10)

The older sample videos described above were rendered by the previous build and still contain generated artwork. The current renderer no longer generates stick figures, diagram fallback frames, or a shared title-card overlay. Every scene must have an approved, rights-cleared photo or video asset; otherwise generation stops with a missing-media error and the project cannot be marked ready. Existing exports are not silently rewritten.

The Settings API reports Wikimedia Commons available, while Pexels and Pixabay API keys are not configured in this workspace. Pexels and Pixabay search paths therefore remain unverified against live keys.

## Real-media sample verification (2026-12-10)

Wikimedia Commons and Pixabay are the configured working providers. Pexels has no key in this workspace. Each scene searches with its own factual query and falls back to broader versions of the same subject. A candidate must match the scene's factual subject word (for example Mars, Martian or Earth), so a generic sunset photo cannot stand in for a Mars scene. Matched scene terms then rank the candidates, with the Commons file title weighted above its description.

Commons imports accept CC0, CC BY, CC BY-SA (including IGO ports) and NASA public domain files that have a clear creator and no extra terms. Downloads use a listed thumbnail size, not the full original, and retry when Wikimedia answers 429. Files that look like charts, maps or logos are skipped.

Scene order in the media search is: a licensed stock clip when the scene asks for camera movement, then a Commons photo, then a stock photo. The bundled Mars sample was rendered again through the production path:

| Scene | Query | Selected media | Provider | License |
| --- | --- | --- | --- | --- |
| 1 | Mars sunset Curiosity rover | Martian-Sunset-O-de-Goursac-Curiosity-2013.jpg | Commons | CC BY-SA 3.0 |
| 2 | Mars dust storm | A Dust Storm on Mars (2005-34-1803).jpg | Commons | Public domain |
| 3 | Mars sunset sky | Sunset on Mars (50695877607).png | Commons | CC0 |
| 4 | Earth sunset ocean horizon | Pixabay video 206272 | Pixabay | Pixabay Content License |

FFprobe confirmed H.264 at 1080×1920, yuv420p, 30 FPS, 28.4 seconds. The quality report passed all 13 checks with a score of 100, including media rights and attribution, narration and picture sync, duration and format. The exported rights record holds source URL, creator, license, evidence and attribution for every item, and the description lists the same credits. Inspected frames show a Mars sunset photo, a Hubble dust-storm photo, a Mars sky photo and a moving ocean-sunset clip.

## Scene media check (2026-12-10)

Every automatically selected photo or clip is now checked against the scene before the render uses it. A local Ollama vision model, `qwen2.5vl:3b`, receives one photo, or three frames from a clip, with the scene label, visual direction and narration. It answers whether the media shows that subject and action. A mismatch rejects the candidate and the next one is tried. The verdict, model name and reason are written to each scene in `metadata.json`. The quality report adds the check "Scene media matches narration".

Verified on this Mac:

- The four sample scenes were checked and matched: Mars sunset, Hubble dust storm, Mars sky, ocean-sunset clip.
- A Mars sunset photo offered for a bank-branch scene was rejected as a mismatch. The model named what it saw instead.
- Without a vision model the check reports `unavailable`, the scene is kept, and the report adds a warning.
- Each check takes about 15–30 seconds on this Mac with the 3B model. A four-scene render is about one to two minutes longer.

Set `OLLAMA_VISION_MODEL` to use a different local vision model. Without it, the studio picks an installed model that reports vision support.

Pixabay search was called for every sample query in both photo and video modes and returned 20 results each time. The imported board clip passed the download, image and video checks, the rights check and the render. Pexels remains unverified because `PEXELS_API_KEY` is empty.
