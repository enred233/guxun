#!/usr/bin/env sh
set -eu

if [ "$#" -eq 0 ]; then
    set -- clean :app:assembleRelease
elif [ "$#" -eq 1 ] && [ "$1" = --incremental ]; then
    set -- :app:assembleRelease
else
    printf '%s\n' 'Usage: sh deploy/build-oss-apk.sh [--incremental]' >&2
    exit 2
fi

repo_root="$(CDPATH='' cd "$(dirname "$0")/.." && pwd)"
cd "$repo_root/android"
sh ./gradlew "$@" '-PserverUrl=' '-PserverCandidates=' '-PapiToken=' '-PdiscoveryUrl='

mkdir -p "$repo_root/dist"
cp app/build/outputs/apk/release/app-release.apk "$repo_root/dist/guxun-oss.apk"
printf '%s\n' 'APK written to dist/guxun-oss.apk'
