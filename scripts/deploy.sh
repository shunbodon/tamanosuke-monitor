#!/bin/sh
# Pi 本番の定型反映: pull + app/detector 再起動。
# 配置: ln -sf ~/tamanosuke-monitor/scripts/deploy.sh ~/deploy.sh
# 実行: ~/deploy.sh
set -eu
cd ~/tamanosuke-monitor
git pull --ff-only
sudo systemctl restart tamanosuke-app tamanosuke-detector
git rev-parse HEAD
systemctl is-active tamanosuke-app tamanosuke-detector
