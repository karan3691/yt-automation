# Shorts Autopilot AI

[![GitHub stars](https://img.shields.io/github/stars/karan3691/yt-automation?style=social)](https://github.com/karan3691/yt-automation/stargazers)
[![GitHub forks](https://img.shields.io/github/forks/karan3691/yt-automation?style=social)](https://github.com/karan3691/yt-automation/forks)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-blue.svg)](https://www.python.org/)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](#contributing)

**An AI studio that produces YouTube Shorts on your own computer, from live trend research to a ready-to-upload vertical video.**

![Shorts Autopilot studio](docs/studio-preview.png)

[Watch the sample Short](samples/mars-blue-sunset.mp4) · [Enhanced cut](samples/engagement-v2/mars-blue-sunset-v2.mp4)

Shorts Autopilot is a local YouTube Shorts production studio. It collects live topic signals, ranks them, checks source evidence, writes narration with a local model, and produces vertical MP4s with local voice and captions. The dashboard holds the production queue, source and rights records, scene editor, publishing calendar, and channel analytics.

## Highlights

- Finds live topics, ranks them, and checks sources.
- Writes the script, hook, and scene plan with a local model.
- Finds rights-cleared photos and clips, then records the source, creator, and license.
- Checks every scene file for sharpness, brightness, native size, stretch, black bars, and black or frozen frames.
- Renders a 1080×1920 MP4 with local voice and burned-in captions.
- Includes a scene editor, quality review, publishing calendar, and channel analytics.
- Supports private upload and scheduled public publishing through the YouTube API.
- Runs locally. Keys stay in `.env` and are never sent to the browser.

## Start on macOS

From this repository, run:

```sh
./scripts/setup.sh
./scripts/start.sh
```

Open [the studio](http://127.0.0.1:8642). To render from bundled material, select **New Short → Generate sample Short**. The project appears in **Video Library** when it passes quality review. The original render and enhanced cut are in [samples](samples/). The current renderer uses only licensed photos or video. The bundled sample searches Wikimedia Commons and Pixabay for each scene and records the source, creator, license and attribution. A local vision model checks each photo or clip against its scene before the render uses it. It includes a measured opening and pacing review.

Setup uses Homebrew for Python 3.12, Node, FFmpeg, and eSpeak NG when missing. It installs the pinned application dependencies, builds the frontend, and downloads the verified Kokoro model files. Ollama is optional for the sample. For live scripts, install and start Ollama. If setup could not reach it, run `ollama pull qwen3:4b` or pull the model set in `OLLAMA_MODEL`. Keep several GiB free for models and renders.

If a topic has too little usable research, open its project and add a public publisher or institution URL under **Research & claims**. Select **Regenerate script** to use the added evidence.

Other commands:

| Command | Purpose |
| --- | --- |
| `./scripts/health.sh` | Check the server, database, FFmpeg and voice model |
| `./scripts/stop.sh` | Stop the local production server |
| `./scripts/dev.sh` | Run the backend and the Vite dashboard at port 5173 |
| `./scripts/setup.sh --with-clipping` | Install optional local Whisper, scene detection, and OpenCV |
| `./scripts/launchd.sh install` | Start the studio at login for the current macOS user |
| `.venv/bin/pytest -q` | Run backend tests, including a real render when prerequisites are available |
| `npm --prefix frontend run build` | Type-check and build the production dashboard |

## Produce a Short from a live topic

1. Set the active content categories in **Settings**. The default focuses on space, science, inventions, and engineering.
2. In **Trends Explorer**, refresh the feeds. The default collection includes official publisher feeds, Google Trends RSS and Google News when available. Enter permitted additional HTTPS RSS feeds in Settings. A YouTube Data API key enables regional charts and recent YouTube reference searches.
3. Open a topic, review its score breakdown and sources, then choose **Generate**. The worker looks for corroborating independent evidence and may reject a topic if the sourcing, script, licensing, or render fails its gate.
4. In **Video Library**, open the editor to play or download the MP4. Inspect scene timing, claims, QA, rights and attribution. Change scenes, caption text, footage, voice or metadata and choose **Save & render** to rerun the checks. Use Settings for caption styling and pronunciation overrides. The editor shows how long the spoken hook takes and when the first scene changes. Scrub the rendered timeline to review cuts. Script and caption edits autosave as a draft. **Save & render** applies them to production. **Compare two openings** renders local previews with the same visual and follow-up narration. The Publishing & performance panel shows schedule, upload status, and available video analytics.

Scores use a 0–100 weighted average of available signals. Coverage shows the share of configured weight for which the app has inputs. Scores with partial coverage are provisional. The **80+ shortlist** filters by score and displays coverage for each result. A missing engagement value appears as unavailable. When YouTube provides one observation, the estimated views/hour is labeled. Later samples can provide a measured views/hour change. RSS-only signals use recency and coverage.

The renderer creates a per-scene visual brief from the narration and scene direction, and ranks relevant, rights-cleared photos or clips. Wikimedia Commons search works without a key. `PEXELS_API_KEY` enables Pexels photos and videos; `PIXABAY_API_KEY` enables Pixabay photos and videos. The legacy `OPTIONAL_STOCK_MEDIA_API_KEY` is still accepted as the Pexels key. Search responses are cached by provider as required, downloaded assets are validated before use, and source, license evidence, creator, and attribution are recorded in project metadata. Provider status is visible in **Settings → Free photo & video sources**; keys are read only by the backend from `.env` and are not returned to the browser. Pexels requires visible product attribution and requests photographer credit; its default quota is 200 requests per hour and 20,000 per month. Pixabay defaults to 100 requests per 60 seconds and requires API responses to be cached for 24 hours. YouTube Data API results are scene-level reference links only; YouTube audiovisual content is not downloaded. Approved local files that you own or are authorized to reuse can be analyzed and clipped under **Media Rights**. Approved audio can be mixed and ducked.

Scene media search uses the project category and scene wording to choose search terms and rank results. Synonym searches retain the scene subject while widening the search to terms such as “relic” for “artifact” or “recall” for “memory.” For known ambiguous subjects, the search looks for evidence of the intended meaning, such as wildlife or cars for “jaguar.”

Each scene has a **Shot type** and a short **Shot intent**. Choose **Photo** for a still or **Video** when the scene needs recorded motion. The studio searches only the selected media type and uses the intent to rank and check candidates. The script generator fills both fields, and you can edit them in **Video Library → Scenes**. Older scenes keep the type of their selected asset or default to Photo when no asset is selected.

Every genre can search Wikimedia Commons and Openverse without a key, plus Pexels and Pixabay when configured. Business, psychology, and podcast categories try stock photos first. Other categories try Commons and Openverse before stock photos. A scene that calls for motion tries available video sources first. Openverse supplies images and the studio checks the license at the original source before reuse. [Openverse API](https://api.openverse.org/v1/)

Under **Settings → Archives by genre**, add a name, genre, and an [Openverse image collection ID](https://api.openverse.org/v1/images/stats/) or the HTTPS URL of a public JSON catalog. Archives are searched first for matching genres and media types. An Openverse collection uses its provider toggle. A JSON catalog can supply JPEG, PNG or WebP photos and MP4, MOV or WebM videos. Each item needs an original record, direct download, creator, and license URL. The app accepts CC0, CC BY, CC BY-SA, and the Creative Commons Public Domain Mark. Include a description to help match the item to a scene.

```json
{
  "items": [
    {
      "kind": "image",
      "title": "Antikythera mechanism fragment",
      "description": "Bronze gears from the ancient Greek astronomical calculator",
      "creator": "Archive photographer",
      "source_url": "https://archive.example.org/records/123",
      "download_url": "https://archive.example.org/media/123.jpg",
      "license_url": "https://creativecommons.org/licenses/by/4.0/"
    }
  ]
}
```

Before rendering a Short or an opening preview, the studio checks every scene photo and clip for sharpness, brightness, native pixel dimensions, stretch indicated by pixel aspect ratio, and baked-in black bars. It scans the selected video trim for black and frozen frames. Automatic search skips weak candidates and tries the next match. When a file blocks a Short, **Quality review** identifies the scene and defect so you can replace it or adjust its trim.

Media provider searches, downloads, and license lookups share a persistent per-host rate limiter. Search responses are cached for 24 hours for Pixabay and Pexels, one hour for Commons and Openverse, and 15 minutes for operator catalogs. Identical concurrent searches share a response. During a provider cooldown the studio can try the other sources. If a scene still needs that provider, the worker requeues the render for the provider’s retry time while other ready jobs can run. [Pixabay API limits](https://pixabay.com/api/docs/) · [Pexels caching guidance](https://help.pexels.com/hc/en-us/articles/900006470063-What-steps-can-I-take-to-avoid-hitting-the-rate-limit)

Use **Production pipeline → Job history → Retry** for a failed Short. With the same applied script, settings, and verified source files, the worker reuses completed media selections, narration, scene encodes, and assembled output. It verifies checkpoint files before reuse. Applying edits or requesting a new script starts fresh render work for the next version.

Scene search compares picture fingerprints with visuals from earlier Shorts. Resized and recompressed copies can match even when their file checksums differ. The studio samples frames from the section of a clip that will be used. When it skips a visual duplicate, it compares eligible replacements by scene relevance, native resolution, sharpness, and exposure. If a manually selected asset repeats an earlier visual, **Quality review** identifies the scene and the earlier Short so you can choose a replacement.

## Connect your YouTube channel

1. Enable **YouTube Data API v3** and **YouTube Analytics API** in a Google Cloud project. Create a **Desktop app** OAuth client. Keep the downloaded JSON outside source control. If the OAuth consent screen is in testing, add the Google account as a test user.
2. Copy `.env.example` to `.env` if needed. Set `GOOGLE_OAUTH_CLIENT_PATH` to the local Desktop client JSON. Optionally fill in `YOUTUBE_API_KEY` for public video discovery. Restart the app. Use the browser location `http://127.0.0.1:8642` for the desktop OAuth loopback flow.
3. Select **Settings → Connect YouTube** and confirm the displayed channel name and ID. The app uses PKCE and stores the token in the local keyring, which uses Keychain on macOS. Ask for revenue access only when you want it.
4. For an explicitly approved private test, switch to **Review**. Approve the finished sample, check the private upload authorization in its editor, and choose **Start private upload test**. The upload starts privately and its ID and status are confirmed through YouTube.
5. Public scheduling requires an API project eligible for public publication. Confirm your project’s audit status and quotas in Google Cloud and YouTube, then set `YOUTUBE_PUBLIC_PROJECT_VERIFIED=true` and reconnect to grant the scheduling scope. Turn on the explicit public scheduling authorization in Settings. If YouTube keeps the video private, inspect it in YouTube Studio and schedule it there once eligible.

The upload protocol persists the resumable session and byte offset before subsequent attempts. If the server loses a session and the app cannot locate the existing video in recent channel uploads, it blocks a fresh insert for that render until reconciliation. You can retry the reconciliation from job history. The app tracks local usage in Google’s separate search, upload, and general quota buckets. Configure the caps in `.env` to match actual project allocations.

Official documentation: [Desktop OAuth](https://developers.google.com/identity/protocols/oauth2/native-app), [video upload and audit restrictions](https://developers.google.com/youtube/data/reference/rest/v3/videos/insert), [resumable uploads](https://developers.google.com/youtube/data/guides/using_resumable_upload_protocol), [quota costs](https://developers.google.com/youtube/data/determine_quota_cost), and [Analytics reports](https://developers.google.com/youtube/analytics/channel_reports).

## Run daily production

- **Dry Run**, the default, produces local files and metadata.
- **Review** requires a passing render, approval and per-video upload authorization.
- **Autopilot** requires explicit public authorization and schedules passing videos through YouTube. The default target is five with a New York schedule of 08:00, 11:00, 14:00, 17:00 and 20:00. These times are configurable. Days with fewer eligible videos produce fewer upload jobs.

Enable recurring production in Settings separately from publishing mode. The worker stores jobs in SQLite, uses UTC internally, resolves local publication times with IANA timezone rules, and skips expired daily work. On restart, unfinished local jobs resume or retry. The top-bar **Pause** stops the worker from starting new production and upload work. An in-flight upload checks the pause between chunks. To change a publication already scheduled on YouTube, use Calendar or YouTube Studio.

The Mac must be awake and the worker running for local inference, rendering, analysis, and uploads. A publication already scheduled on YouTube can proceed with the Mac offline.

## Cost, storage, and deployment

- Local Ollama and Kokoro are the default. OpenAI becomes available only after configuring the key, choosing the provider, and setting positive daily and monthly budgets. The app reserves a conservative upper bound before the request and records estimated usage from returned token counts. No automatic paid fallback is configured.
- The worker maintains a SQLite backup when scheduled and on demand. Output lives under `storage/rendered/<project>/<version>`. Export the MP4 and sidecars from the editor. Back up `storage` together with `.env` and the OAuth client config as appropriate. Keep credentials out of exported content.
- A Dockerfile is included for optional Linux dry-run use. The Mac’s Keychain and the host’s Ollama are not available inside the container by default. Preload the two Kokoro files from the setup script into the mounted `storage/models` directory and make the storage writable to UID 10001. Build with `docker build -t shorts-autopilot .` and bind to localhost with `docker run --rm -p 127.0.0.1:8642:8642 -v "$PWD/storage:/studio/storage" shorts-autopilot`. Docker was unavailable on the development Mac.
- The app binds to loopback by default. An externally reachable deployment requires its own authentication, access controls, and secret storage.

See [PROGRESS.md](PROGRESS.md) and the [verification report](docs/verification.md) for tested behavior and outstanding scope.

## Contributing

Issues and pull requests are welcome. You can help by:

- Reporting a bug or a weak media case with a sample file.
- Adding a media or research provider and improving source coverage.
- Improving the documentation, tests, or dashboard.

If this project helps you, give it a star and share it with others. Forks and feedback help it grow.

## License

MIT. See [LICENSE](LICENSE).
