#!/usr/bin/env bash
# sysprep.sh - reboot the worker exactly once.
# Launched detached (as root) by LinuxWorker.reboot_and_wait(); the controller
# waits for /proc/sys/kernel/random/boot_id to change and then continues the test.
#
# Add any pre-reboot prep here (drop caches, set GPU power profile, stop services...).
set -euo pipefail

sync
sleep 3            # give the SSH session time to return before we go down
systemctl reboot
