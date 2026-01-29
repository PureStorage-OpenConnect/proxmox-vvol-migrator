#!/bin/bash
# Install script for VMware to Proxmox Migrator
# Run as root on the application server

set -e

INSTALL_DIR="/opt/migrator"
BACKEND_SERVICE="migrator-backend"
FRONTEND_SERVICE="migrator-frontend"
VENV_DIR="$INSTALL_DIR/backend/venv"
SSL_DIR="$INSTALL_DIR/ssl"
SSL_KEY="$SSL_DIR/server.key"
SSL_CERT="$SSL_DIR/server.crt"

echo "=== VMware to Proxmox Migrator Installation ==="

# Check if running as root
if [ "$EUID" -ne 0 ]; then
    echo "ERROR: Please run as root"
    exit 1
fi

# Detect script directory (where the source files are)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "Source directory: $SCRIPT_DIR"
echo "Install directory: $INSTALL_DIR"

# Create install directory
mkdir -p "$INSTALL_DIR"

# Generate SSL certificates if they don't exist
echo "Setting up SSL certificates..."
mkdir -p "$SSL_DIR"
chmod 700 "$SSL_DIR"

if [ ! -f "$SSL_KEY" ] || [ ! -f "$SSL_CERT" ]; then
    echo "Generating self-signed SSL certificate..."

    # Get the server's IP address and hostname for the certificate
    IP_ADDR=$(hostname -I | awk '{print $1}')
    HOSTNAME=$(hostname -f 2>/dev/null || hostname)

    # Create a config file for the certificate with SAN (Subject Alternative Names)
    cat > "$SSL_DIR/openssl.cnf" << EOF
[req]
default_bits = 2048
prompt = no
default_md = sha256
distinguished_name = dn
x509_extensions = v3_req

[dn]
C = US
ST = State
L = City
O = Pure Storage VMware Migrator
CN = ${HOSTNAME}

[v3_req]
basicConstraints = CA:FALSE
keyUsage = nonRepudiation, digitalSignature, keyEncipherment
subjectAltName = @alt_names

[alt_names]
DNS.1 = ${HOSTNAME}
DNS.2 = localhost
IP.1 = ${IP_ADDR}
IP.2 = 127.0.0.1
EOF

    # Generate the certificate (valid for 365 days)
    openssl req -x509 -nodes -days 365 \
        -newkey rsa:2048 \
        -keyout "$SSL_KEY" \
        -out "$SSL_CERT" \
        -config "$SSL_DIR/openssl.cnf"

    chmod 600 "$SSL_KEY"
    chmod 644 "$SSL_CERT"

    echo "SSL certificate generated:"
    echo "  Key:  $SSL_KEY"
    echo "  Cert: $SSL_CERT"
    echo "  Valid for: ${HOSTNAME}, ${IP_ADDR}, localhost"
else
    echo "SSL certificates already exist, skipping generation"
    echo "  To regenerate, delete: $SSL_DIR/server.key and $SSL_DIR/server.crt"
fi

# Copy backend files
echo "Copying backend files..."
if [ -d "$SCRIPT_DIR/backend" ]; then
    cp -r "$SCRIPT_DIR/backend" "$INSTALL_DIR/"
else
    echo "ERROR: backend directory not found in $SCRIPT_DIR"
    exit 1
fi

# Copy scripts directory (includes lvm_filter.sh and live_mirror.py)
echo "Copying scripts..."
mkdir -p "$INSTALL_DIR/scripts"

# Copy live_mirror.py to scripts directory
if [ -f "$SCRIPT_DIR/live_mirror.py" ]; then
    cp "$SCRIPT_DIR/live_mirror.py" "$INSTALL_DIR/scripts/"
    chmod +x "$INSTALL_DIR/scripts/live_mirror.py"
    # Also keep a copy in legacy location for compatibility
    cp "$SCRIPT_DIR/live_mirror.py" "$INSTALL_DIR/"
    chmod +x "$INSTALL_DIR/live_mirror.py"
else
    echo "WARNING: live_mirror.py not found, skipping"
fi

# Copy other scripts
if [ -d "$SCRIPT_DIR/scripts" ]; then
    cp "$SCRIPT_DIR/scripts/"* "$INSTALL_DIR/scripts/" 2>/dev/null || true
    chmod +x "$INSTALL_DIR/scripts/"*.sh 2>/dev/null || true
    chmod +x "$INSTALL_DIR/scripts/"*.py 2>/dev/null || true
fi

# Copy frontend if exists
if [ -d "$SCRIPT_DIR/frontend" ]; then
    echo "Copying frontend files..."
    cp -r "$SCRIPT_DIR/frontend" "$INSTALL_DIR/"
fi

# Install python3-venv if not available
echo "Checking Python venv support..."
if ! python3 -c "import ensurepip" 2>/dev/null; then
    echo "Installing python3-venv package..."
    if command -v apt-get &>/dev/null; then
        apt-get update -qq
        apt-get install -y python3-venv
    elif command -v dnf &>/dev/null; then
        dnf install -y python3-libs
    elif command -v yum &>/dev/null; then
        yum install -y python3-libs
    elif command -v pacman &>/dev/null; then
        pacman -Sy --noconfirm python
    else
        echo "ERROR: Could not detect package manager. Please install python3-venv manually."
        exit 1
    fi
fi

# Create Python virtual environment
echo "Setting up Python virtual environment..."
# Remove broken venv if activate script doesn't exist
if [ -d "$VENV_DIR" ] && [ ! -f "$VENV_DIR/bin/activate" ]; then
    echo "Removing broken virtual environment..."
    rm -rf "$VENV_DIR"
fi
if [ ! -d "$VENV_DIR" ]; then
    python3 -m venv "$VENV_DIR"
    if [ ! -f "$VENV_DIR/bin/activate" ]; then
        echo "ERROR: Failed to create virtual environment"
        exit 1
    fi
fi

# Install Python dependencies
echo "Installing Python dependencies..."
source "$VENV_DIR/bin/activate"
pip install --upgrade pip
pip install -r "$INSTALL_DIR/backend/requirements.txt"
deactivate

# Install frontend dependencies if frontend exists
if [ -d "$INSTALL_DIR/frontend" ]; then
    # Check if npm is installed, if not install Node.js and npm
    if ! command -v npm &>/dev/null; then
        echo "Installing Node.js and npm..."
        if command -v apt-get &>/dev/null; then
            apt-get update -qq
            apt-get install -y nodejs npm
        elif command -v dnf &>/dev/null; then
            dnf install -y nodejs npm
        elif command -v yum &>/dev/null; then
            curl -fsSL https://rpm.nodesource.com/setup_20.x | bash -
            yum install -y nodejs
        elif command -v pacman &>/dev/null; then
            pacman -Sy --noconfirm nodejs npm
        else
            echo "ERROR: Could not detect package manager. Please install Node.js and npm manually."
            exit 1
        fi
    fi

    echo "Installing frontend dependencies..."
    cd "$INSTALL_DIR/frontend"
    npm install
    cd -
fi

# Copy systemd service files
echo "Installing systemd services..."
if [ -f "$SCRIPT_DIR/migrator-backend.service" ]; then
    cp "$SCRIPT_DIR/migrator-backend.service" /etc/systemd/system/
else
    echo "WARNING: migrator-backend.service not found in $SCRIPT_DIR"
fi

if [ -f "$SCRIPT_DIR/migrator-frontend.service" ]; then
    cp "$SCRIPT_DIR/migrator-frontend.service" /etc/systemd/system/
else
    echo "WARNING: migrator-frontend.service not found in $SCRIPT_DIR"
fi

# Reload systemd
echo "Reloading systemd..."
systemctl daemon-reload

# Enable and start backend service
echo "Enabling and starting backend service..."
systemctl enable ${BACKEND_SERVICE}
systemctl restart ${BACKEND_SERVICE}

# Enable and start frontend service if it exists
if [ -f "/etc/systemd/system/${FRONTEND_SERVICE}.service" ]; then
    echo "Enabling and starting frontend service..."
    systemctl enable ${FRONTEND_SERVICE}
    systemctl restart ${FRONTEND_SERVICE}
fi

# Wait for services to start
sleep 3

# Check status
echo ""
echo "=== Installation Complete ==="
echo ""
echo "Backend status:"
systemctl status ${BACKEND_SERVICE} --no-pager || true
echo ""

if [ -f "/etc/systemd/system/${FRONTEND_SERVICE}.service" ]; then
    echo "Frontend status:"
    systemctl status ${FRONTEND_SERVICE} --no-pager || true
    echo ""
fi

echo "Service management commands:"
echo "  systemctl status ${BACKEND_SERVICE}    - Check backend status"
echo "  systemctl restart ${BACKEND_SERVICE}   - Restart backend"
echo "  systemctl status ${FRONTEND_SERVICE}   - Check frontend status"
echo "  systemctl restart ${FRONTEND_SERVICE}  - Restart frontend"
echo "  journalctl -u ${BACKEND_SERVICE} -f    - View backend logs"
echo "  journalctl -u ${FRONTEND_SERVICE} -f   - View frontend logs"
echo ""
IP_ADDR=$(hostname -I | awk '{print $1}')
echo "=== HTTPS Endpoints (TLS enabled) ==="
echo ""
echo "API endpoint:      https://${IP_ADDR}:8000"
echo "Frontend endpoint: https://${IP_ADDR}:5173"
echo ""
echo "NOTE: Using self-signed certificates. Your browser will show a security warning."
echo "      You can safely proceed - add an exception for the certificate."
echo ""
echo "SSL certificate location: $SSL_DIR"
echo "  - To regenerate certificates, delete the files and re-run install.sh"
echo ""
