# Contributing to GuXun

Thank you for taking the time to contribute. The project is intentionally small: a FastAPI backend, a scoring package, and a Kotlin / Compose Android client. Changes that keep that focus — clear behavior, tests, and no baked-in secrets — are the most useful.

## Development Setup

You will need Python 3.12+, JDK 17, and (for the Android app) an Android SDK that includes platform 37.2 and Build Tools 36.0.0.

### Backend and scoring

From the repository root:

```sh
python3.12 -m venv backend/.venv
source backend/.venv/bin/activate          # Windows: backend\.venv\Scripts\activate
python -m pip install -r backend/requirements.txt
python -m pip install -e scoring pytest
cp .env.example backend/.env               # local Uvicorn reads backend/.env
# Docker Compose uses a root .env instead; see deploy/README.md
```

Set `API_TOKEN` in `backend/.env`. For local model scoring, also set `OPENAI_API_KEY` (and `OPENAI_BASE_URL` if you are not using official OpenAI). `SCORER=heuristic` runs without a key.

Start the API from `backend/`:

```sh
cd backend
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

On Windows you can also run `backend/scripts/run.ps1` after creating `backend/.venv`.

Docker-based setup is documented in [deploy/README.md](deploy/README.md).

### Android

Open or build the `android/` Gradle project with JDK 17. Set `sdk.dir` in `android/local.properties`. The public / OSS build must leave `serverUrl`, `serverCandidates`, and `apiToken` empty; the first-run screen asks the user for a server. To produce the release APK used in GitHub Releases:

```sh
sh deploy/build-oss-apk.sh
# Windows: .\deploy\build-oss-apk.ps1
```

## Tests

Run the scoring and backend suites from the repository root, with the virtualenv that has both packages installed:

```sh
backend/.venv/bin/python -m pytest -q scoring/tests backend/tests
```

Run Android JVM unit tests from `android/`:

```sh
cd android
./gradlew testDebugUnitTest
# Windows: .\gradlew.bat testDebugUnitTest
```

Please add or update tests for behavior changes. In particular, cover new environment toggles, scoring edge cases, and Android connection / onboarding logic. Do not add tests that require live API keys or a production database.

## Pull Requests

Use the [issue forms](https://github.com/enred233/guxun/issues/new/choose) for bug reports and feature requests. The [release workflow](.github/workflows/release.yml) tests `v*` tags and uploads the OSS APK with its SHA-256 checksum.

- Keep the diff focused. Explain what changed and why.
- Match the surrounding code style. Do not reformat files you are not otherwise changing.
- Update docs when you change user-facing behavior, environment variables, or the API. If the change belongs in the root README, update both [README.md](README.md) and [README_CN.md](README_CN.md).
- Never commit `.env`, keys, tokens, personal APKs, databases, or logs. The OSS client must not ship a default server or access token.
- Unofficial feed and quote integrations are for personal self-hosted use. Do not add scraping that ignores robots or published terms, and keep new sources behind environment toggles.
- By contributing, you agree that your work is licensed under the [MIT License](LICENSE).
