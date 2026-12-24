#!/bin/sh
set -eu
git pull --ff-only
git rev-parse HEAD
