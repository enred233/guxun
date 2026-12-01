#!/usr/bin/env sh
set -eu

repo_root="$(CDPATH='' cd "$(dirname "$0")/.." && pwd)"
cd "$repo_root/android"
sh ./gradlew clean :app:assembleRelease '-PserverUrl=' '-PserverCandidates=' '-PapiToken=' '-PdiscoveryUrl='

mkdir -p "$repo_root/dist"
cp app/build/outputs/apk/release/app-release.apk "$repo_root/dist/guxun-oss.apk"
printf '%s\n' 'APK written to dist/guxun-oss.apk'
