"""Proxmox VE client."""
import os
from typing import Optional, List, Dict, Any
import paramiko

from ..config import settings

# Try to import proxmoxer
try:
    from proxmoxer import ProxmoxAPI
    PROXMOX_SDK_AVAILABLE = True
except ImportError:
    PROXMOX_SDK_AVAILABLE = False


def get_setting(env_key: str, settings_attr: str, default=None):
    """Get setting from env (runtime) or settings (startup), with fallback."""
    return os.environ.get(env_key) or getattr(settings, settings_attr, default)


class ProxmoxClient:
    """Client for Proxmox VE operations."""

    def __init__(
        self,
        host: Optional[str] = None,
        user: Optional[str] = None,
        password: Optional[str] = None,
        verify_ssl: bool = False
    ):
        if not PROXMOX_SDK_AVAILABLE:
            raise ImportError("Proxmoxer not available. Install with: pip install proxmoxer")

        self.host = host or get_setting("PROXMOX_HOST", "proxmox_host")
        self.user = user or get_setting("PROXMOX_USER", "proxmox_user")
        self.password = password or get_setting("PROXMOX_PASSWORD", "proxmox_password")
        self.verify_ssl = verify_ssl if verify_ssl else get_setting("PROXMOX_VERIFY_SSL", "proxmox_verify_ssl", False)
        self._api = None
        # SSH password - use separate setting if provided, otherwise fall back to API password
        self.ssh_password = get_setting("PROXMOX_SSH_PASSWORD", "proxmox_ssh_password") or self.password
    
    def connect(self):
        """Establish connection to Proxmox."""
        if self._api:
            return
        
        self._api = ProxmoxAPI(
            self.host,
            user=self.user,
            password=self.password,
            verify_ssl=self.verify_ssl
        )
    
    def disconnect(self):
        """Disconnect from Proxmox."""
        self._api = None
    
    def list_nodes(self) -> List[Dict[str, Any]]:
        """List all nodes with their load information."""
        self.connect()
        
        nodes = []
        for node in self._api.nodes.get():
            node_info = {
                "name": node["node"],
                "status": node.get("status", "unknown"),
                "cpu": node.get("cpu", 0),
                "maxcpu": node.get("maxcpu", 0),
                "mem": node.get("mem", 0),
                "maxmem": node.get("maxmem", 0),
                "disk": node.get("disk", 0),
                "maxdisk": node.get("maxdisk", 0),
            }
            # Calculate load percentage
            if node_info["maxcpu"] > 0:
                node_info["cpu_percent"] = round(node_info["cpu"] * 100, 1)
            if node_info["maxmem"] > 0:
                node_info["mem_percent"] = round(node_info["mem"] / node_info["maxmem"] * 100, 1)
            nodes.append(node_info)
        
        return nodes
    
    def get_least_busy_node(self) -> str:
        """Get the node with lowest combined CPU and memory usage."""
        nodes = self.list_nodes()
        
        # Filter to only online nodes
        online_nodes = [n for n in nodes if n["status"] == "online"]
        if not online_nodes:
            raise RuntimeError("No online Proxmox nodes available")
        
        # Score by combined CPU + memory usage
        def score(node):
            return node.get("cpu_percent", 100) + node.get("mem_percent", 100)
        
        best_node = min(online_nodes, key=score)
        return best_node["name"]
    
    def get_next_vmid(self) -> int:
        """Get the next available VMID."""
        self.connect()
        return self._api.cluster.nextid.get()
    
    def list_networks(self, node: str) -> List[Dict[str, Any]]:
        """List available networks (bridges and SDN vnets) on a node."""
        self.connect()
        
        networks = []
        
        # Get bridges
        for net in self._api.nodes(node).network.get():
            if net.get("type") in ["bridge", "OVSBridge"]:
                networks.append({
                    "name": net["iface"],
                    "type": net["type"],
                    "active": net.get("active", False),
                })
        
        # Try to get SDN vnets
        try:
            for vnet in self._api.cluster.sdn.vnets.get():
                networks.append({
                    "name": vnet["vnet"],
                    "type": "sdn",
                    "zone": vnet.get("zone", ""),
                })
        except Exception:
            pass  # SDN might not be configured
        
        return networks
    
    def list_storages(self, node: str) -> List[Dict[str, Any]]:
        """List available storages on a node."""
        self.connect()
        
        storages = []
        for storage in self._api.nodes(node).storage.get():
            storages.append({
                "name": storage["storage"],
                "type": storage.get("type", "unknown"),
                "content": storage.get("content", ""),
                "avail": storage.get("avail", 0),
                "total": storage.get("total", 0),
                "used": storage.get("used", 0),
            })
        
        return storages
    
    @staticmethod
    def map_vmware_scsi_to_proxmox(vmware_controller: Optional[str]) -> str:
        """Map VMware SCSI controller type to Proxmox scsihw.

        VMware controller types:
            - ParaVirtualSCSIController: VMware Paravirtual SCSI (best performance)
            - VirtualLsiLogicSASController: LSI Logic SAS
            - VirtualLsiLogicController: LSI Logic Parallel
            - VirtualBusLogicController: BusLogic Parallel (legacy)

        Proxmox scsihw options:
            - pvscsi: VMware Paravirtual SCSI (requires pvscsi driver)
            - virtio-scsi-single: VirtIO SCSI single queue (best for Linux)
            - virtio-scsi-pci: VirtIO SCSI multi-queue
            - lsi: LSI 53C895A (LSI Logic Parallel compatible)
            - megasas: LSI MegaRAID SAS (LSI SAS compatible)
            - lsi53c810: LSI 53C810 (very old, legacy)

        Returns the best matching Proxmox controller type.
        """
        if not vmware_controller:
            # Default to pvscsi for VMware migrations - most common
            return "pvscsi"

        mapping = {
            "ParaVirtualSCSIController": "pvscsi",      # Direct match - VMware PVSCSI
            "VirtualLsiLogicSASController": "megasas",  # LSI SAS -> MegaRAID SAS
            "VirtualLsiLogicController": "lsi",         # LSI Parallel -> LSI 53C895A
            "VirtualBusLogicController": "lsi",         # BusLogic -> LSI (closest match)
        }

        return mapping.get(vmware_controller, "pvscsi")

    def create_vm(
        self,
        node: str,
        vmid: int,
        name: str,
        cores: int,
        memory_mb: int,
        disks: List[Dict[str, str]],  # [{"scsi0": "/dev/mapper/xxx"}, ...]
        networks: List[Dict[str, str]],  # [{"net0": "bridge=vmbr0"}, ...]
        firmware: str = "bios",  # "bios" or "efi"
        efi_storage: str = "local-lvm",  # Storage for EFI disk
        scsihw: str = "pvscsi",  # SCSI controller type
        **extra_config
    ) -> Dict[str, Any]:
        """Create a new VM with raw LUN disks."""
        self.connect()

        config = {
            "vmid": vmid,
            "name": name,
            "cores": cores,
            "memory": memory_mb,
            "scsihw": scsihw,
            "boot": "order=scsi0",
            "ostype": "l26",  # Linux 2.6+ kernel
            **extra_config,
        }

        # Handle EFI firmware
        if firmware == "efi":
            config["bios"] = "ovmf"  # OVMF is the UEFI firmware for Proxmox
            # EFI requires an efidisk for storing UEFI variables
            config["efidisk0"] = f"{efi_storage}:1,efitype=4m,pre-enrolled-keys=0"
            # Machine type should be q35 for UEFI
            config["machine"] = "q35"
            print(f"Creating VM with EFI firmware (OVMF), efidisk on {efi_storage}")
        else:
            config["bios"] = "seabios"  # Traditional BIOS
            print(f"Creating VM with BIOS firmware (SeaBIOS)")

        # Add disks
        for disk in disks:
            config.update(disk)

        # Add networks
        for net in networks:
            config.update(net)

        # Create returns a task UPID
        upid = self._api.nodes(node).qemu.create(**config)

        # Wait for task to complete
        self._wait_for_task(node, upid)

        # Verify the VM exists
        try:
            vm_status = self._api.nodes(node).qemu(vmid).status.current.get()
            if not vm_status:
                raise RuntimeError(f"VM {vmid} was not created successfully")
        except Exception as e:
            raise RuntimeError(f"Failed to verify VM {vmid} creation: {e}")

        return {"vmid": vmid, "node": node, "name": name}

    def _wait_for_task(self, node: str, upid: str, timeout: int = 60) -> dict:
        """Wait for a Proxmox task to complete."""
        import time
        start = time.time()
        while time.time() - start < timeout:
            task_status = self._api.nodes(node).tasks(upid).status.get()
            if task_status.get("status") == "stopped":
                if task_status.get("exitstatus") != "OK":
                    raise RuntimeError(f"Task failed: {task_status.get('exitstatus')}")
                return task_status
            time.sleep(1)
        raise RuntimeError(f"Task {upid} timed out after {timeout}s")

    def start_vm(self, node: str, vmid: int) -> bool:
        """Start a VM."""
        self.connect()
        self._api.nodes(node).qemu(vmid).status.start.post()
        return True

    def stop_vm(self, node: str, vmid: int, force: bool = False) -> bool:
        """Stop a VM."""
        self.connect()
        if force:
            self._api.nodes(node).qemu(vmid).status.stop.post()
        else:
            self._api.nodes(node).qemu(vmid).status.shutdown.post()
        return True

    def delete_vm(self, node: str, vmid: int, destroy_disks: bool = False) -> bool:
        """Delete a VM."""
        self.connect()
        try:
            # Check if VM exists first
            status = self._api.nodes(node).qemu(vmid).status.current.get()

            # Stop VM if running
            if status.get("status") == "running":
                self._api.nodes(node).qemu(vmid).status.stop.post()
                # Wait for VM to stop
                import time
                for _ in range(30):
                    time.sleep(1)
                    status = self._api.nodes(node).qemu(vmid).status.current.get()
                    if status.get("status") != "running":
                        break

            # Delete VM (destroy-unreferenced-disks=1 removes disks not on shared storage)
            params = {}
            if destroy_disks:
                params["destroy-unreferenced-disks"] = 1
                params["purge"] = 1

            upid = self._api.nodes(node).qemu(vmid).delete(**params)
            self._wait_for_task(node, upid)
            print(f"Deleted VM {vmid} on node {node}")
            return True
        except Exception as e:
            if "does not exist" in str(e) or "not exist" in str(e):
                print(f"VM {vmid} does not exist on {node}, nothing to delete")
                return True
            raise

    def get_vm_status(self, node: str, vmid: int) -> Dict[str, Any]:
        """Get VM status."""
        self.connect()
        return self._api.nodes(node).qemu(vmid).status.current.get()

    def update_vm_config(self, node: str, vmid: int, **config) -> bool:
        """Update VM configuration."""
        self.connect()
        self._api.nodes(node).qemu(vmid).config.put(**config)
        return True

    def _get_ssh_host(self, node: str) -> str:
        """Get the SSH host to connect to for a given node."""
        # Use configured SSH host if available, otherwise use the node name
        ssh_host = get_setting("PROXMOX_SSH_HOST", "proxmox_ssh_host")
        if ssh_host:
            return ssh_host
        # Fallback: try node name with domain
        return node if "." in node else f"{node}.local"

    def check_device_exists(self, node: str, device_path: str) -> bool:
        """Check if a device path exists on a SPECIFIC node via SSH.

        Connects to SSH gateway and then hops to the target node.
        Verifies both:
        1. The WWN appears in multipath -ll output
        2. The /dev/mapper/xxx block device exists
        """
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        ssh_host = self._get_ssh_host(node)
        ssh_user = get_setting("PROXMOX_SSH_USER", "proxmox_ssh_user") or "root"
        ssh_key = get_setting("PROXMOX_SSH_KEY_PATH", "proxmox_ssh_key_path")

        try:
            ssh.connect(
                ssh_host,
                username=ssh_user,
                key_filename=ssh_key,
                password=self.ssh_password if not ssh_key else None,
            )

            # Extract WWN from device path (e.g., /dev/mapper/3624a9370xxx -> 3624a9370xxx)
            wwn = device_path.split("/")[-1] if "/" in device_path else device_path

            # Build the check command
            check_cmd = f"multipath -ll 2>/dev/null | grep -q '{wwn}' && test -b {device_path} && echo 'exists'"

            # Determine if we need to SSH hop to the target node
            stdin, stdout, stderr = ssh.exec_command("hostname -s")
            current_host = stdout.read().decode().strip()

            if node == current_host or node.split('.')[0] == current_host:
                # We're already on the target node
                cmd = check_cmd
            else:
                # SSH hop to the target node
                cmd = f"ssh -o StrictHostKeyChecking=no -o BatchMode=yes {node} '{check_cmd}'"

            stdin, stdout, stderr = ssh.exec_command(cmd)
            output = stdout.read().decode().strip()

            if output == "exists":
                return True
            else:
                # Get more details for debugging
                if node == current_host or node.split('.')[0] == current_host:
                    debug_cmd = f"multipath -ll 2>/dev/null | grep '{wwn}' || echo 'WWN not in multipath'"
                else:
                    debug_cmd = f"ssh -o StrictHostKeyChecking=no -o BatchMode=yes {node} \"multipath -ll 2>/dev/null | grep '{wwn}' || echo 'WWN not in multipath'\""

                stdin, stdout, stderr = ssh.exec_command(debug_cmd)
                debug_output = stdout.read().decode().strip()
                print(f"Device check on {node}: {debug_output}")
                return False
        except Exception as e:
            print(f"Error checking device {device_path} on {node}: {e}")
            return False
        finally:
            ssh.close()

    def rescan_scsi_on_node(self, ssh, node_name: str) -> str:
        """Run SCSI rescan commands on a specific node via SSH.

        Args:
            ssh: Connected SSH client (to the SSH gateway host)
            node_name: The node to rescan (will SSH to it from gateway)

        Returns:
            Output from the rescan commands
        """
        # Build the rescan command - install sg3-utils if rescan-scsi-bus.sh not found
        rescan_cmd = """
# Check if rescan-scsi-bus.sh exists, install sg3-utils if not
if ! command -v rescan-scsi-bus.sh &> /dev/null && ! [ -x /usr/bin/rescan-scsi-bus.sh ]; then
    echo "rescan-scsi-bus.sh not found, installing sg3-utils..."
    apt-get update -qq && apt-get install -y -qq sg3-utils 2>&1 || echo "Failed to install sg3-utils"
fi

# Run the rescan
rescan-scsi-bus.sh -a -r -u 2>&1 || /usr/bin/rescan-scsi-bus.sh -a -r -u 2>&1 || {
    echo 'rescan-scsi-bus.sh still not found, using fallback'
    for host in /sys/class/scsi_host/host*/scan; do echo '- - -' > $host 2>/dev/null; done
    for port in /sys/class/fc_host/host*/issue_lip; do echo 1 > $port 2>/dev/null; done
}
iscsiadm -m session --rescan 2>/dev/null || true
nvme rescan 2>/dev/null || true
sleep 3
multipath -r 2>/dev/null || true
sleep 2
echo "=== Multipath devices on $(hostname) ==="
multipath -ll 2>/dev/null | head -20
"""
        # SSH to the target node and run rescan
        # If node_name matches the SSH host, run directly; otherwise SSH hop
        ssh_host = self._get_ssh_host(node_name)
        current_host_cmd = "hostname -s"
        stdin, stdout, stderr = ssh.exec_command(current_host_cmd)
        current_host = stdout.read().decode().strip()

        if node_name == current_host or node_name.split('.')[0] == current_host:
            # We're already on this node, run directly
            stdin, stdout, stderr = ssh.exec_command(rescan_cmd)
        else:
            # SSH hop to the target node
            hop_cmd = f"ssh -o StrictHostKeyChecking=no -o BatchMode=yes {node_name} '{rescan_cmd}'"
            stdin, stdout, stderr = ssh.exec_command(hop_cmd)

        output = stdout.read().decode()
        errors = stderr.read().decode()
        if errors and "Warning" not in errors:
            print(f"Rescan errors on {node_name}: {errors[:200]}")

        return output

    def rescan_scsi(self, target_node: str) -> bool:
        """Rescan SCSI/FC/iSCSI/NVMe on ALL nodes in the cluster.

        Connects to the SSH gateway host and then rescans each node.
        """
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        ssh_host = self._get_ssh_host(target_node)
        ssh_user = get_setting("PROXMOX_SSH_USER", "proxmox_ssh_user") or "root"
        ssh_key = get_setting("PROXMOX_SSH_KEY_PATH", "proxmox_ssh_key_path")

        try:
            ssh.connect(
                ssh_host,
                username=ssh_user,
                key_filename=ssh_key,
                password=self.ssh_password if not ssh_key else None,
            )

            # Get list of all nodes in the cluster
            nodes = self.list_nodes()
            node_names = [n["name"] for n in nodes if n.get("status") == "online"]

            if not node_names:
                # Fallback to just the target node
                node_names = [target_node]

            print(f"Rescanning storage on cluster nodes: {node_names}")

            # Rescan each node
            for node_name in node_names:
                print(f"Rescanning node: {node_name}")
                output = self.rescan_scsi_on_node(ssh, node_name)
                print(f"Rescan output from {node_name}:\n{output[:500]}")

            return True
        finally:
            ssh.close()

    def _ensure_lvm_filter_script(self, ssh, node_name: str) -> bool:
        """Ensure the lvm_filter.sh script is up-to-date on the target node.

        Always copies the script from the local app server to ensure latest version.
        """
        script_path = "/opt/migrator/scripts/lvm_filter.sh"
        local_script_path = "/opt/migrator/scripts/lvm_filter.sh"

        # Always copy the script to ensure it's up-to-date
        try:
            with open(local_script_path, 'r') as f:
                script_content = f.read()

            # Create directory and write script via SSH
            # Use base64 encoding to safely transfer the script content
            import base64
            encoded = base64.b64encode(script_content.encode()).decode()

            write_cmd = f"ssh {node_name} 'mkdir -p /opt/migrator/scripts && echo {encoded} | base64 -d > {script_path} && chmod +x {script_path}'"
            stdin, stdout, stderr = ssh.exec_command(write_cmd, timeout=30)
            stdout.read()  # Wait for completion
            err = stderr.read().decode()
            if err:
                print(f"  Warning copying script to {node_name}: {err}")
            return True
        except Exception as e:
            print(f"  Error copying script to {node_name}: {e}")
            return False

    def add_lvm_filter(self, wwn: str) -> bool:
        """Add a WWN to the LVM filter on ALL nodes to prevent VG activation.

        Must be called BEFORE presenting the LUN to the host (before SCSI rescan).
        Copies the filter script to nodes if needed.
        """
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        ssh_host = get_setting("PROXMOX_SSH_HOST", "proxmox_ssh_host")
        ssh_user = get_setting("PROXMOX_SSH_USER", "proxmox_ssh_user") or "root"
        ssh_key = get_setting("PROXMOX_SSH_KEY_PATH", "proxmox_ssh_key_path")

        try:
            ssh.connect(
                ssh_host,
                username=ssh_user,
                key_filename=ssh_key,
                password=self.ssh_password if not ssh_key else None,
            )

            # Get all online nodes
            nodes = self.list_nodes()
            node_names = [n["name"] for n in nodes if n.get("status") == "online"]

            for node_name in node_names:
                print(f"Adding LVM filter for {wwn} on {node_name}")
                # Ensure script exists on node
                self._ensure_lvm_filter_script(ssh, node_name)
                # Run the script
                cmd = f"ssh {node_name} '/opt/migrator/scripts/lvm_filter.sh add {wwn}'"
                stdin, stdout, stderr = ssh.exec_command(cmd, timeout=30)
                output = stdout.read().decode().strip()
                if output:
                    print(f"  {node_name}: {output}")

            return True
        except Exception as e:
            print(f"Error adding LVM filter for {wwn}: {e}")
            return False
        finally:
            ssh.close()

    def remove_lvm_filter(self, wwn: str) -> bool:
        """Remove a WWN from the LVM filter on ALL nodes.

        Should be called after cleanup is complete.
        """
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        ssh_host = get_setting("PROXMOX_SSH_HOST", "proxmox_ssh_host")
        ssh_user = get_setting("PROXMOX_SSH_USER", "proxmox_ssh_user") or "root"
        ssh_key = get_setting("PROXMOX_SSH_KEY_PATH", "proxmox_ssh_key_path")

        try:
            ssh.connect(
                ssh_host,
                username=ssh_user,
                key_filename=ssh_key,
                password=self.ssh_password if not ssh_key else None,
            )

            # Get all online nodes
            nodes = self.list_nodes()
            node_names = [n["name"] for n in nodes if n.get("status") == "online"]

            for node_name in node_names:
                print(f"Removing LVM filter for {wwn} on {node_name}")
                # Ensure script exists on node (should already be there, but be safe)
                self._ensure_lvm_filter_script(ssh, node_name)
                # Run the script
                cmd = f"ssh {node_name} '/opt/migrator/scripts/lvm_filter.sh remove {wwn}'"
                stdin, stdout, stderr = ssh.exec_command(cmd, timeout=30)
                output = stdout.read().decode().strip()
                if output:
                    print(f"  {node_name}: {output}")

            return True
        except Exception as e:
            print(f"Error removing LVM filter for {wwn}: {e}")
            return False
        finally:
            ssh.close()

    def run_live_mirror(self, node: str, vmid: int, storage: str, log_callback=None) -> bool:
        """Run the live_mirror.py script on the SPECIFIC Proxmox node where VM is running.

        Args:
            node: Target Proxmox node name
            vmid: VM ID
            storage: Target storage name
            log_callback: Optional callback function that receives each output line
        """
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        ssh_host = self._get_ssh_host(node)
        ssh_user = get_setting("PROXMOX_SSH_USER", "proxmox_ssh_user") or "root"
        ssh_key = get_setting("PROXMOX_SSH_KEY_PATH", "proxmox_ssh_key_path")

        try:
            ssh.connect(
                ssh_host,
                username=ssh_user,
                key_filename=ssh_key,
                password=self.ssh_password if not ssh_key else None,
            )

            # Check if we're on the right node or need to SSH hop
            stdin, stdout, stderr = ssh.exec_command("hostname -s")
            current_host = stdout.read().decode().strip()

            # Remote path where script will be placed on Proxmox nodes
            remote_script_path = "/opt/migrator/scripts/live_mirror.py"

            # Local path to the script on the application server
            local_script_path = None
            possible_paths = [
                "/opt/migrator/scripts/live_mirror.py",  # New standard location
                "/opt/migrator/live_mirror.py",  # Legacy location
                os.path.join(os.path.dirname(__file__), "..", "..", "..", "live_mirror.py"),
            ]
            for path in possible_paths:
                abs_path = os.path.abspath(path)
                if os.path.exists(abs_path):
                    local_script_path = abs_path
                    break

            if local_script_path:
                # Ensure scripts directory exists on gateway node
                ssh.exec_command("mkdir -p /opt/migrator/scripts")

                # Upload script from application server to gateway node using SFTP
                print(f"Uploading live_mirror.py from {local_script_path} to gateway {ssh_host}:{remote_script_path}")
                sftp = ssh.open_sftp()
                try:
                    sftp.put(local_script_path, remote_script_path)
                    sftp.chmod(remote_script_path, 0o755)
                    print(f"Uploaded live_mirror.py to gateway node")
                finally:
                    sftp.close()
            else:
                print(f"Warning: Could not find local live_mirror.py, using existing script on gateway node")

            # Use unbuffered python output for real-time streaming
            base_cmd = f"python3 -u {remote_script_path} {vmid} {storage}"

            if node == current_host or node.split('.')[0] == current_host:
                # We're on the correct node, run directly
                cmd = base_cmd
                print(f"Running live_mirror on local node {node}")
            else:
                # SSH hop to the target node - always copy script to ensure latest version
                print(f"SSH hopping to {node} to run live_mirror")

                # Ensure scripts directory exists on target node and copy script
                print(f"Copying {remote_script_path} to {node}")
                mkdir_cmd = f"ssh -o StrictHostKeyChecking=no -o BatchMode=yes {node} 'mkdir -p /opt/migrator/scripts'"
                ssh.exec_command(mkdir_cmd)

                copy_cmd = f"scp -o StrictHostKeyChecking=no -o BatchMode=yes {remote_script_path} {node}:{remote_script_path}"
                stdin, stdout, stderr = ssh.exec_command(copy_cmd)
                exit_code = stdout.channel.recv_exit_status()
                if exit_code != 0:
                    copy_err = stderr.read().decode()
                    raise RuntimeError(f"Failed to copy live_mirror.py to {node}: {copy_err}")
                print(f"Copied {remote_script_path} to {node}")

                cmd = f"ssh -o StrictHostKeyChecking=no -o BatchMode=yes {node} '{base_cmd}'"

            # Execute with streaming output
            stdin, stdout, stderr = ssh.exec_command(cmd, timeout=3600, get_pty=True)

            # Stream output line by line
            all_output = []
            for line in iter(stdout.readline, ""):
                line = line.rstrip()
                if line:
                    all_output.append(line)
                    print(f"[live_mirror] {line}")
                    if log_callback:
                        try:
                            log_callback(line)
                        except Exception as e:
                            print(f"Log callback error: {e}")

            exit_code = stdout.channel.recv_exit_status()
            errors = stderr.read().decode()

            if exit_code != 0:
                raise RuntimeError(f"live_mirror failed: {errors}\n" + "\n".join(all_output))

            return True
        finally:
            ssh.close()

    def is_device_in_use(self, node: str, wwid: str) -> tuple[bool, str]:
        """Check if a multipath device is currently in use on a specific node.

        Returns: (is_in_use: bool, details: str)
        """
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        ssh_host = self._get_ssh_host(node)
        ssh_user = get_setting("PROXMOX_SSH_USER", "proxmox_ssh_user") or "root"
        ssh_key = get_setting("PROXMOX_SSH_KEY_PATH", "proxmox_ssh_key_path")

        try:
            ssh.connect(
                ssh_host,
                username=ssh_user,
                key_filename=ssh_key,
                password=self.ssh_password if not ssh_key else None,
            )

            # Check if we need to SSH hop to the target node
            stdin, stdout, stderr = ssh.exec_command("hostname -s")
            current_host = stdout.read().decode().strip()

            use_ssh_hop = not (node == current_host or node.split('.')[0] == current_host)

            def run_cmd(command: str) -> str:
                if use_ssh_hop:
                    escaped_cmd = command.replace('"', '\\"')
                    full_cmd = f'ssh -o StrictHostKeyChecking=no -o BatchMode=yes {node} "{escaped_cmd}"'
                else:
                    full_cmd = command
                stdin, stdout, stderr = ssh.exec_command(full_cmd)
                return stdout.read().decode().strip()

            # Check if device exists
            exists = run_cmd(f"test -b /dev/mapper/{wwid} && echo 'exists'")
            if exists != "exists":
                return False, "device does not exist"

            # Check fuser - who has the device open
            fuser_result = run_cmd(f"fuser -v /dev/mapper/{wwid} 2>&1 || true")
            if fuser_result and "kvm" in fuser_result.lower():
                return True, f"device in use by KVM: {fuser_result}"

            # Check dmsetup open count - extract just the number
            open_count_output = run_cmd(f"dmsetup info {wwid} 2>/dev/null | grep 'Open count'")
            if open_count_output:
                # Output format: "Open count:        3"
                parts = open_count_output.split(":")
                if len(parts) >= 2:
                    try:
                        open_count = int(parts[1].strip())
                        if open_count > 0:
                            return True, f"device has open count: {open_count}"
                    except ValueError:
                        pass

            return False, "device is not in use"

        except Exception as e:
            return True, f"error checking device: {e}"
        finally:
            ssh.close()

    def cleanup_multipath_device(self, node: str, wwid: str, force: bool = False) -> bool:
        """Remove a multipath device from a specific node, including underlying SCSI devices.

        Args:
            node: The node name to clean up on
            wwid: The multipath WWID
            force: If False (default), refuses to clean up a device that is in use.
                   If True, attempts cleanup anyway (may fail or cause issues).

        Returns: True if cleanup successful, raises exception otherwise.
        """
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        ssh_host = self._get_ssh_host(node)
        ssh_user = get_setting("PROXMOX_SSH_USER", "proxmox_ssh_user") or "root"
        ssh_key = get_setting("PROXMOX_SSH_KEY_PATH", "proxmox_ssh_key_path")

        try:
            ssh.connect(
                ssh_host,
                username=ssh_user,
                key_filename=ssh_key,
                password=self.ssh_password if not ssh_key else None,
            )

            # Check if we need to SSH hop to the target node
            stdin, stdout, stderr = ssh.exec_command("hostname -s")
            current_host = stdout.read().decode().strip()

            use_ssh_hop = not (node == current_host or node.split('.')[0] == current_host)

            def run_cmd(command: str) -> str:
                """Run command, optionally via SSH hop."""
                if use_ssh_hop:
                    # Escape double quotes and wrap in double quotes for SSH
                    escaped_cmd = command.replace('"', '\\"')
                    full_cmd = f'ssh -o StrictHostKeyChecking=no -o BatchMode=yes {node} "{escaped_cmd}"'
                else:
                    full_cmd = command
                stdin, stdout, stderr = ssh.exec_command(full_cmd)
                return stdout.read().decode().strip()

            # Step 0: Check if device exists
            exists = run_cmd(f"test -b /dev/mapper/{wwid} && echo 'exists'")
            if exists != "exists":
                print(f"Device {wwid} does not exist on {node}, nothing to clean up")
                return True

            # Step 0.5: Check if device is in use (unless force=True)
            if not force:
                fuser_result = run_cmd(f"fuser /dev/mapper/{wwid} 2>&1 || true")
                if fuser_result and fuser_result.strip():
                    raise RuntimeError(f"Device {wwid} is still in use on {node}: {fuser_result}. Cannot clean up safely.")

                open_count_output = run_cmd(f"dmsetup info {wwid} 2>/dev/null | grep 'Open count'")
                if open_count_output:
                    parts = open_count_output.split(":")
                    if len(parts) >= 2:
                        try:
                            open_count = int(parts[1].strip())
                            if open_count > 0:
                                raise RuntimeError(f"Device {wwid} has open count {open_count} on {node}. Cannot clean up safely.")
                        except ValueError:
                            pass

            # Step 1: Get the underlying SCSI devices before removing the multipath map
            result = run_cmd(f"multipath -ll {wwid} 2>/dev/null | grep -oE 'sd[a-z]+' | sort -u")
            scsi_devices = result.split() if result else []
            print(f"Found SCSI devices for {wwid}: {scsi_devices}")

            # Step 2: Find and deactivate any LVM VGs on this device (including partitions)
            # This is necessary because source VMs may have LVM on their disks
            vg_result = run_cmd(f"pvs --noheadings -o vg_name /dev/mapper/{wwid}* 2>/dev/null | tr -d ' ' | sort -u")
            vg_names = [vg for vg in vg_result.split() if vg]
            for vg in vg_names:
                print(f"Deactivating VG {vg} on {wwid}")
                run_cmd(f"vgchange -an {vg} 2>/dev/null || true")

            # Step 3: Remove any dmsetup devices (LVs) that depend on partitions of this multipath
            partitions_result = run_cmd(f"ls /dev/mapper/{wwid}-part* 2>/dev/null || true")
            if partitions_result:
                for part in partitions_result.split():
                    part_name = part.split("/")[-1]
                    # Check for holders (LVM LVs using this partition as PV)
                    holders_result = run_cmd(f"ls /sys/block/$(basename $(readlink {part}))/holders/ 2>/dev/null || true")
                    for holder in holders_result.split():
                        if holder:
                            print(f"Removing holder device {holder}")
                            run_cmd(f"dmsetup remove {holder} 2>/dev/null || true")

            # Step 4: Remove kpartx partition mappings
            run_cmd(f"kpartx -d /dev/mapper/{wwid} 2>/dev/null || true")

            # Step 5: Manually remove any remaining partition dm devices
            for i in range(1, 10):  # Handle up to 9 partitions
                run_cmd(f"dmsetup remove {wwid}-part{i} 2>/dev/null || true")

            # Step 6: Wait for udev to settle
            run_cmd("udevadm settle")

            # Step 7: Flush the multipath device first
            run_cmd(f"multipath -f {wwid} 2>/dev/null || true")

            # Step 8: Delete the multipath map using multipathd
            run_cmd(f"multipathd -k'del map {wwid}' 2>/dev/null || true")

            # Step 9: Delete the underlying SCSI devices
            for dev in scsi_devices:
                if dev:
                    run_cmd(f"echo 1 > /sys/block/{dev}/device/delete 2>/dev/null || true")
                    print(f"Deleted SCSI device: {dev}")

            # Step 10: Final cleanup - run multipath to clear any stale entries
            run_cmd("multipath -W 2>/dev/null || true")

            print(f"Cleaned up multipath device {wwid} on {node}")
            return True
        finally:
            ssh.close()

    def cleanup_multipath_all_nodes(self, wwid: str) -> bool:
        """Remove a multipath device from ALL cluster nodes."""
        try:
            nodes = self.get_nodes()
            online_nodes = [n["node"] for n in nodes if n.get("status") == "online"]
            print(f"Cleaning up multipath {wwid} on nodes: {online_nodes}")

            for node in online_nodes:
                try:
                    self.cleanup_multipath_device(node, wwid)
                except Exception as e:
                    print(f"Warning: Failed to cleanup {wwid} on {node}: {e}")

            return True
        except Exception as e:
            print(f"Error cleaning up multipath on all nodes: {e}")
            return False

