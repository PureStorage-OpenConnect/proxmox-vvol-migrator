#!/bin/bash
# Uninstall script for Pure vVOL VMware to Proxmox Migrator
# Run as root on the application server

set -e

INSTALL_DIR="/opt/migrator"
BACKEND_SERVICE="migrator-backend"
FRONTEND_SERVICE="migrator-frontend"
SSL_DIR="$INSTALL_DIR/ssl"

echo "=== Pure vVOL VMware to Proxmox Migrator Uninstall ==="
echo ""

# Check if running as root
if [ "$EUID" -ne 0 ]; then
    echo "ERROR: Please run as root"
    exit 1
fi

# Confirm uninstall
read -p "This will completely remove the migrator application. Continue? [y/N] " -n 1 -r
echo ""
if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    echo "Uninstall cancelled."
    exit 0
fi

# Stop services
echo "Stopping services..."
systemctl stop ${BACKEND_SERVICE} 2>/dev/null || true
systemctl stop ${FRONTEND_SERVICE} 2>/dev/null || true

# Disable services
echo "Disabling services..."
systemctl disable ${BACKEND_SERVICE} 2>/dev/null || true
systemctl disable ${FRONTEND_SERVICE} 2>/dev/null || true

# Remove systemd service files
echo "Removing systemd service files..."
rm -f /etc/systemd/system/${BACKEND_SERVICE}.service
rm -f /etc/systemd/system/${FRONTEND_SERVICE}.service

# Reload systemd
systemctl daemon-reload

# Remove application directory
if [ -d "$INSTALL_DIR" ]; then
    echo "Removing application directory: $INSTALL_DIR"
    rm -rf "$INSTALL_DIR"
else
    echo "Application directory not found: $INSTALL_DIR"
fi

echo ""
echo "=== Uninstall Complete ==="
echo ""
echo "The following have been removed:"
echo "  - Systemd services (${BACKEND_SERVICE}, ${FRONTEND_SERVICE})"
echo "  - Application directory ($INSTALL_DIR)"
echo "  - SSL certificates ($SSL_DIR)"
echo "  - Configuration and database"
echo ""
echo "Note: Node.js and Python packages installed system-wide were NOT removed."
echo "      To remove them, use your package manager (apt, dnf, yum, pacman)."
echo ""

