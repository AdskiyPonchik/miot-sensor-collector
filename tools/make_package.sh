#!/bin/sh
# Builds the deployment package dist/miot-sensor-collector-<version>.tar.gz
# from a commit (default HEAD): the tracked files of that commit, unpacked
# into a directory miot-sensor-collector/. Uncommitted changes are not in it.
# Installation: DEPLOY.md.
set -eu

ref=${1:-HEAD}
cd "$(git rev-parse --show-toplevel)"
version=$(git describe --tags --always "$ref")
out=dist/miot-sensor-collector-$version.tar.gz

mkdir -p dist
git archive --format=tar.gz --prefix=miot-sensor-collector/ -o "$out" "$ref"
echo "$out"
