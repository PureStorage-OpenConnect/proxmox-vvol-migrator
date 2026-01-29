#!/bin/bash
# Wrapper script to uninstall Pure vVOL VMware to Proxmox Migrator
# Run as root on the application server

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Check if running as root
if [ "$EUID" -ne 0 ]; then
    echo "ERROR: Please run as root"
    exit 1
fi

# Run the actual uninstall script
exec "$SCRIPT_DIR/migrator/uninstall.sh" "$@"

