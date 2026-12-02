# Self-host GuXun

## Docker Compose

From the repository root, copy the example configuration.

```sh
cp .env.example .env
mkdir -p data
```

In PowerShell, use `Copy-Item .env.example .env` and `New-Item -ItemType Directory -Force data`.
On Linux with a standard Docker installation, give the container's non-root user access to the bind mount with `sudo chown 10001:10001 ./data`.

Set `API_TOKEN` in `.env` if the service requires authentication. Set `SCORER=heuristic` for local scoring without an LLM, or fill in the provider settings for BYOK.

```sh
docker compose up -d --build --wait
curl http://127.0.0.1:8000/v1/health
```

To deploy a prebuilt image, switch from `build` to the commented `image` entry in `docker-compose.yml`. Choose `latest` or a release tag such as `v1.2.0`, then run `docker compose pull` and `docker compose up -d --wait`.

The database and LLM usage ledger are persisted under `./data`. To apply changes to `.env`, run `docker compose up -d` again.

## Linux with systemd

Place a checkout at `/opt/guxun` and make it readable by the service account. The example uses Python 3.12.
Adjust the paths in the unit and the commands below if you choose a different checkout location.

```sh
cd /opt/guxun
python3.12 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements.txt ./scoring

sudo useradd --system --user-group --shell /usr/sbin/nologin guxun
sudo install -d -o guxun -g guxun -m 0750 backend/data backend/logs
sudo install -o root -g guxun -m 0640 backend/.env.example backend/.env
sudoedit /opt/guxun/backend/.env

sudo install -m 0644 deploy/systemd/guxun-backend.service /etc/systemd/system/guxun-backend.service
sudo systemctl daemon-reload
sudo systemctl enable --now guxun-backend
curl http://127.0.0.1:8000/v1/health
```

Create the service user and environment file once. After editing the configuration, run `sudo systemctl restart guxun-backend`. View service logs with `journalctl -u guxun-backend`.

## Connect the Android app

On first launch, enter the backend's address as reachable from your phone, for example `http://192.168.1.20:8000` on your LAN or an HTTPS URL on your tailnet. Enter the server's `API_TOKEN` if configured. Tap **测试连接**, then **保存并进入**. If you skipped setup, open **我的** to edit and save the server settings. Keep host and firewall access limited to your intended network, and use HTTPS if sending a token over an untrusted network.

## Build the OSS APK

Use the repository's Gradle wrapper with JDK 17 and the Android SDK packages required by [app/build.gradle.kts](../android/app/build.gradle.kts). Use `JAVA_HOME` for the JDK and `ANDROID_HOME`, `ANDROID_SDK_ROOT`, or `android/local.properties` with `sdk.dir` for the SDK.

```powershell
.\deploy\build-oss-apk.ps1
```

```sh
sh deploy/build-oss-apk.sh
```

Both scripts build a clean Release APK by default, using the existing debug signing configuration, and write it to `dist/guxun-oss.apk`. For repeated local builds, use `.\deploy\build-oss-apk.ps1 -Incremental` or `sh deploy/build-oss-apk.sh --incremental` to skip the clean step and let Gradle reuse unchanged outputs. Keep the default clean build for release artifacts. Both modes override the bundled server address, candidate addresses, access token, and discovery URL with empty values.

Release CI sets fake local server defaults and verifies that they are not bundled. Before distributing a local OSS build, check the APK archive, signature, application ID, version, and empty release configuration from the repository root:

    python3 deploy/check_oss_apk.py dist/guxun-oss.apk --build-tools "$ANDROID_HOME/build-tools/36.0.0" --version 1.2.0

On Windows, use `python` and `--build-tools "$env:ANDROID_HOME\build-tools\36.0.0"`. Set `--version` to the expected Android `versionName` without the leading `v` from the release tag.

Unofficial news and quote feeds are intended for personal research. Review the third-party terms before use. Do not redistribute this data commercially.
