#!/usr/bin/env python3
"""
Live migrate Proxmox VM disks from raw /dev/... to an LVM-backed Proxmox storage,
with a *live* mirror + switchover and config rewrite.

Usage:

  # Move ALL scsiX disks for VM 107 to storage 'iscsi'
  python3 live_mirror.py 107 iscsi

  # Move ONLY scsi0 for VM 107 to storage 'iscsi'
  python3 live_mirror.py 107 scsi0 iscsi

Semantics:
- If 2 args:  <vmid> <dest_storage>          => all scsiX disks
- If 3 args:  <vmid> <scsi_id> <dest_storage> => only that scsiX

For each selected disk (e.g. scsi0):
- Determine current path from /etc/pve/qemu-server/<VMID>.conf
- Find VG for dest_storage from /etc/pve/storage.cfg (lvm: <dest_storage> vgname ...)
- Create (or reuse) LV /dev/<VG>/vm-<VMID>-disk-<N> (N is scsi index: scsi0 -> 0)
- Open a single QMP session and:
    qmp_capabilities
    human-monitor-command: drive_mirror -f drive-<scsi_id> <LV_PATH> raw
    Poll query-block-jobs until mirror job (type=mirror) is ready
    If no job ever appears, assume nothing to mirror and continue
    If job is ready, block-job-complete (live switchover)
- Rewrite scsiX line in VM config to:
    scsiX: <dest_storage>:vm-<VMID>-disk-<N>,<other_options>
so GUI sees it as datastore-backed and Move disk works as usual.
"""

import os
import sys
import json
import time
import socket
import subprocess
import re
from typing import Any, Dict, List, Optional

# Override print to always flush for SSH visibility
_print = print
def print(*args, **kwargs):
    kwargs.setdefault('flush', True)
    _print(*args, **kwargs)

STORAGE_CFG = "/etc/pve/storage.cfg"
VM_CONF_DIR = "/etc/pve/qemu-server"

def run(cmd: List[str], check: bool = True, capture: bool = True) -> str:
    result = subprocess.run(
        cmd,
        check=check,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
        text=True,
    )
    return result.stdout if capture else ""

def get_vm_status(vmid: int) -> str:
    out = run(["qm", "status", str(vmid)])
    for line in out.splitlines():
        if line.startswith("status:"):
            return line.split(":", 1)[1].strip()
    return "unknown"

def load_storage_vg(storage_id: str) -> str:
    """
    Parse /etc/pve/storage.cfg and return vgname for the given LVM storage_id.
    Simpler, robust parser: find "lvm: <storage_id>", then read vgname line.
    """
    if not os.path.isfile(STORAGE_CFG):
        raise RuntimeError(f"{STORAGE_CFG} not found")

    in_target = False
    vgname: Optional[str] = None

    with open(STORAGE_CFG, "r") as f:
        for line in f:
            stripped = line.strip()
            if not stripped:
                continue

            # New stanza header (line starts with non-whitespace)
            if not line[0].isspace() and ":" in stripped:
                parts = stripped.split(":", 1)
                stype = parts[0].strip()
                sid = parts[1].strip()
                in_target = (stype == "lvm" and sid == storage_id)
                continue

            # Indented line (tab or space)
            if in_target and line[0].isspace():
                if stripped.startswith("vgname "):
                    vgname = stripped.split(None, 1)[1].strip()
                    break

    if not vgname:
        raise RuntimeError(f"Storage '{storage_id}' has no vgname in {STORAGE_CFG}")
    return vgname

def parse_vm_conf(vmid: int) -> List[str]:
    conf_path = os.path.join(VM_CONF_DIR, f"{vmid}.conf")
    if not os.path.isfile(conf_path):
        raise RuntimeError(f"VM config {conf_path} not found")
    with open(conf_path, "r") as f:
        return f.readlines()

def write_vm_conf(vmid: int, lines: List[str]) -> None:
    conf_path = os.path.join(VM_CONF_DIR, f"{vmid}.conf")
    with open(conf_path, "w") as f:
        f.writelines(lines)

def list_scsi_disks(conf_lines: List[str]) -> List[str]:
    ids = []
    for line in conf_lines:
        if line.startswith("scsi") and ":" in line:
            disk_id = line.split(":", 1)[0].strip()
            # Only match scsiN where N is a number (not scsihw, etc.)
            if re.match(r"^scsi\d+$", disk_id):
                ids.append(disk_id)
    return ids

def get_scsi_path(conf_lines: List[str], scsi_id: str) -> str:
    for line in conf_lines:
        if line.startswith(scsi_id + ":"):
            after = line.split(":", 1)[1].strip()
            first = after.split(",", 1)[0].strip()
            return first
    raise RuntimeError(f"No {scsi_id} line found in VM config")

def find_next_disk_index(vg_name: str, vmid: int) -> int:
    """Find the next available disk index for vm-<vmid>-disk-<N> in the given VG."""
    # List existing LVs for this VM
    try:
        result = run(["lvs", "--noheadings", "-o", "lv_name", vg_name], check=True)
        existing_lvs = result.strip().split()
    except Exception:
        existing_lvs = []

    # Find all disk indices already in use
    pattern = re.compile(rf"^vm-{vmid}-disk-(\d+)$")
    used_indices = set()
    for lv in existing_lvs:
        lv = lv.strip()
        m = pattern.match(lv)
        if m:
            used_indices.add(int(m.group(1)))

    # Find next available index
    idx = 0
    while idx in used_indices:
        idx += 1
    return idx

def ensure_lv_for_disk(vg_name: str, vmid: int, scsi_id: str, source_dev: str) -> str:
    """
    Ensure LV for disk exists with correct size.
    LV name = vm-<vmid>-disk-<N> where N is the next available index.
    Returns LV path: /dev/<vg_name>/<lv_name>
    """
    if not os.path.exists(source_dev):
        raise RuntimeError(f"{scsi_id}: source device {source_dev} does not exist")

    source_size_bytes = int(run(["blockdev", "--getsize64", source_dev]).strip())
    source_size_mb = (source_size_bytes + 1024 * 1024 - 1) // (1024 * 1024)

    # Check if there's already an LV of the correct size for this VM
    # (may have been partially created in a previous run)
    try:
        result = run(["lvs", "--noheadings", "-o", "lv_name,lv_size", "--units", "m", vg_name], check=True)
        for line in result.strip().split('\n'):
            parts = line.split()
            if len(parts) >= 2:
                lv_name = parts[0].strip()
                lv_size_str = parts[1].strip().rstrip('mM')
                try:
                    lv_size_mb = float(lv_size_str)
                except ValueError:
                    continue
                # Check if this is a disk for our VM with ~correct size
                if lv_name.startswith(f"vm-{vmid}-disk-"):
                    # Size should match within 10MB (for rounding)
                    if abs(lv_size_mb - source_size_mb) < 10:
                        lv_path = f"/dev/{vg_name}/{lv_name}"
                        print(f"   {scsi_id}: Found existing LV with correct size: {lv_path}")
                        return lv_path
    except Exception as e:
        print(f"   {scsi_id}: Warning checking existing LVs: {e}")

    # Find next available disk index
    disk_idx = find_next_disk_index(vg_name, vmid)
    lv_name = f"vm-{vmid}-disk-{disk_idx}"
    lv_path = f"/dev/{vg_name}/{lv_name}"

    print(f"   {scsi_id}: Creating LV {lv_name} in VG {vg_name}, size ~{source_size_mb} MiB")

    run(
        [
            "lvcreate",
            "-L",
            f"{source_size_mb}M",
            "-n",
            lv_name,
            vg_name,
            "-y",
            "-Wy",
        ],
        check=True,
        capture=False,
    )

    if not os.path.exists(lv_path):
        raise RuntimeError(f"{scsi_id}: LV {lv_path} was not created correctly")

    return lv_path

class QMPClient:
    def __init__(self, sock_path: str):
        self.sock_path = sock_path
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(sock_path)
        # greeting
        self._read_one()

    def _read_one(self) -> Dict[str, Any]:
        buf = b""
        while b"\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("QMP connection closed")
            buf += chunk
        line, _, _ = buf.partition(b"\n")
        if not line.strip():
            return {}
        return json.loads(line.decode("utf-8"))

    def cmd(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        data = (json.dumps(payload) + "\n").encode("utf-8")
        self.sock.sendall(data)
        while True:
            resp = self._read_one()
            if not resp:
                continue
            if "QMP" in resp:
                continue
            if "event" in resp:
                continue
            return resp

    def close(self):
        self.sock.close()

def mirror_one_disk(
    qmp: QMPClient,
    scsi_id: str,
    source_path: str,
    lv_path: str,
) -> bool:
    """
    Perform live mirror + switchover for one disk using QMP blockdev-mirror.
    scsi_id like 'scsi0' => drive name 'drive-scsi0'.
    Uses native QMP commands (not HMP) for QEMU 10.x compatibility.

    Returns: True if mirror completed successfully, False if it failed or never started.
    Raises: RuntimeError for critical errors that should abort the migration.
    """
    drive_name = f"drive-{scsi_id}"
    job_id = f"mirror-{scsi_id}"
    target_node = f"mirror-target-{scsi_id}"
    print(f"-> QMP mirror for {scsi_id}: {source_path} -> {lv_path}")

    # Check if there's an existing mirror job we can resume
    print(f"   {scsi_id}: Checking for existing mirror job...")
    resp = qmp.cmd({"execute": "query-block-jobs"})
    existing_job = None
    if "error" not in resp:
        for job in resp.get("return", []):
            if job.get("device") == job_id and job.get("type") == "mirror":
                existing_job = job
                break
    
    if existing_job:
        ready = existing_job.get("ready", False)
        offset = existing_job.get("offset", 0)
        length = existing_job.get("len", 1)
        pct = 100.0 * offset / length if length > 0 else 0
        print(f"   {scsi_id}: Found existing mirror job: {pct:.1f}% complete, ready={ready}")
        
        if ready:
            # Job is ready! Just complete the switchover
            print(f"   {scsi_id}: Mirror job is ready, completing switchover...")
            complete_resp = qmp.cmd({
                "execute": "block-job-complete",
                "arguments": {"device": job_id}
            })
            if "error" in complete_resp:
                print(f"   {scsi_id}: Warning: block-job-complete error: {complete_resp['error']}")
            else:
                # Wait for completion
                for _ in range(60):
                    time.sleep(1)
                    check = qmp.cmd({"execute": "query-block-jobs"})
                    still_exists = any(j.get("device") == job_id for j in check.get("return", []))
                    if not still_exists:
                        print(f"   {scsi_id}: Mirror job completed successfully (resumed)")
                        return True
                print(f"   {scsi_id}: Warning: Timed out waiting for job completion")
            return True  # Job was ready, completion was attempted
        else:
            # Job exists but not ready - let it continue running
            print(f"   {scsi_id}: Mirror job in progress, monitoring...")
            # Fall through to the polling loop below, but skip blockdev-add
            # Actually, we need to jump to the polling section
            # For simplicity, just monitor until ready
            for poll_count in range(720):
                time.sleep(5)
                resp = qmp.cmd({"execute": "query-block-jobs"})
                if "error" in resp:
                    raise RuntimeError(f"{scsi_id}: query-block-jobs error: {resp['error']}")
                
                jobs = resp.get("return", [])
                job = None
                for j in jobs:
                    if j.get("device") == job_id and j.get("type") == "mirror":
                        job = j
                        break
                
                if job is None:
                    print(f"   {scsi_id}: Mirror job completed automatically")
                    return True
                
                offset = job.get("offset", 0)
                length = job.get("len", 1)
                pct = 100.0 * offset / length if length > 0 else 0
                ready = job.get("ready", False)
                print(f"   {scsi_id}: {pct:.1f}% ({offset/(1024**3):.1f}GB / {length/(1024**3):.1f}GB), ready={ready}")
                
                if ready:
                    print(f"   {scsi_id}: Mirror job is ready; completing switchover")
                    complete_resp = qmp.cmd({
                        "execute": "block-job-complete",
                        "arguments": {"device": job_id}
                    })
                    if "error" in complete_resp:
                        raise RuntimeError(f"{scsi_id}: block-job-complete error: {complete_resp['error']}")
                    
                    for _ in range(60):
                        time.sleep(1)
                        check = qmp.cmd({"execute": "query-block-jobs"})
                        still_exists = any(j.get("device") == job_id for j in check.get("return", []))
                        if not still_exists:
                            print(f"   {scsi_id}: Mirror completed and switched over")
                            return True
                    raise RuntimeError(f"{scsi_id}: Timed out waiting for job to finish after complete")
            raise RuntimeError(f"{scsi_id}: Mirror job timed out after 60 minutes")

    # No existing job - need to start fresh
    # First cancel any stale job (shouldn't exist but just in case)
    print(f"   {scsi_id}: Cleaning up any stale mirror job '{job_id}'")
    cancel_resp = qmp.cmd({
        "execute": "block-job-cancel",
        "arguments": {
            "device": job_id,
            "force": True
        }
    })
    if "error" not in cancel_resp:
        print(f"   {scsi_id}: Cancelled stale mirror job '{job_id}'")
        time.sleep(2)

    # Now remove blockdev (must be done AFTER cancelling the job that uses it)
    print(f"   {scsi_id}: Cleaning up any existing blockdev '{target_node}'")
    cleanup_resp = qmp.cmd({
        "execute": "blockdev-del",
        "arguments": {
            "node-name": target_node
        }
    })
    if "error" not in cleanup_resp:
        print(f"   {scsi_id}: Removed existing blockdev '{target_node}'")
        time.sleep(1)

    # Query block info to find the source node BELOW the throttle for later cleanup
    # Proxmox expects the throttle node (drive-scsi0) to remain as the top node.
    # We need to replace the node BELOW the throttle, not the throttle itself.
    #
    # In modern QEMU/Proxmox 8+, query-block often has empty 'device' fields.
    # We use query-named-block-nodes to find the throttle node by its expected name.
    print(f"   {scsi_id}: Querying named-block-nodes to find source node below throttle...")

    top_node_name = drive_name  # Expected: "drive-scsi0"
    source_node_name = None  # The node BELOW throttle that we'll replace
    source_file = None

    named_resp = qmp.cmd({"execute": "query-named-block-nodes"})
    if "error" in named_resp:
        print(f"   {scsi_id}: query-named-block-nodes error: {named_resp['error']}")
    elif "return" in named_resp:
        # Build a map of node-name -> node info
        nodes_map = {n.get("node-name"): n for n in named_resp["return"]}

        # Find the throttle node by its expected name
        throttle_node = nodes_map.get(top_node_name)
        if throttle_node:
            top_driver = throttle_node.get("drv", "")
            source_file = throttle_node.get("file", "")
            print(f"   {scsi_id}: Found throttle node '{top_node_name}': drv={top_driver}")

            if top_driver == "throttle":
                # Find the 'file' child in children array
                for child in throttle_node.get("children", []):
                    if child.get("child") == "file":
                        source_node_name = child.get("node-name")
                        # Get the file path from the child node
                        child_node = nodes_map.get(source_node_name)
                        if child_node:
                            source_file = child_node.get("file", source_file)
                        print(f"   {scsi_id}: Found node below throttle: {source_node_name} -> {source_file}")
                        break
                if not source_node_name:
                    print(f"   {scsi_id}: WARNING: Could not find 'file' child of throttle node")
            else:
                # Not a throttle node (unexpected for Proxmox 8+), use it directly
                source_node_name = top_node_name
                print(f"   {scsi_id}: Node '{top_node_name}' is not throttle (drv={top_driver}), using directly")
        else:
            # Throttle node not found - list what we have
            all_nodes = list(nodes_map.keys())
            print(f"   {scsi_id}: WARNING: Throttle node '{top_node_name}' not found. Available nodes: {all_nodes}")

    # Now add the target blockdev for the LV
    print(f"   {scsi_id}: Adding target blockdev '{target_node}' for {lv_path}")
    resp = qmp.cmd({
        "execute": "blockdev-add",
        "arguments": {
            "driver": "raw",
            "node-name": target_node,
            "file": {
                "driver": "host_device",
                "filename": lv_path
            }
        }
    })
    if "error" in resp:
        raise RuntimeError(f"{scsi_id}: blockdev-add error: {resp['error']}")
    print(f"   {scsi_id}: Target blockdev added successfully")

    # Start mirror via QMP blockdev-mirror
    # Use 'replaces' with the node BELOW the throttle (like Proxmox does).
    # This makes QEMU swap the source node with the target node when mirror completes.
    # After completion, we call blockdev-del on the source node to clean it up.
    print(f"   {scsi_id}: Starting blockdev-mirror job '{job_id}'")
    mirror_args = {
        "job-id": job_id,
        "device": drive_name,
        "target": target_node,
        "sync": "full",
    }

    if source_node_name:
        mirror_args["replaces"] = source_node_name
        print(f"   {scsi_id}: Using 'replaces' to swap '{source_node_name}' with '{target_node}'")

    resp = qmp.cmd({
        "execute": "blockdev-mirror",
        "arguments": mirror_args
    })
    if "error" in resp:
        raise RuntimeError(f"{scsi_id}: blockdev-mirror error: {resp['error']}")
    print(f"   {scsi_id}: blockdev-mirror command accepted")

    # Immediately verify the job was created
    time.sleep(1)
    verify_resp = qmp.cmd({"execute": "query-block-jobs"})
    if "error" not in verify_resp:
        jobs = verify_resp.get("return", [])
        job_found = any(j.get("device") == job_id for j in jobs)
        if job_found:
            print(f"   {scsi_id}: Mirror job '{job_id}' confirmed started")
        else:
            print(f"   {scsi_id}: WARNING: Mirror job '{job_id}' not found immediately after start!")
            print(f"   {scsi_id}: Current jobs: {[j.get('device') for j in jobs]}")

    # Poll for mirror job until ready
    print(f"   {scsi_id}: Polling query-block-jobs until mirror job is ready")
    job_ever_seen = False
    for poll_count in range(720):  # up to ~60 minutes for large disks
        time.sleep(5)
        resp = qmp.cmd({"execute": "query-block-jobs"})
        if "error" in resp:
            raise RuntimeError(f"{scsi_id}: query-block-jobs error: {resp['error']}")

        jobs = resp.get("return", [])

        # Find our specific job
        job = None
        for j in jobs:
            if j.get("device") == job_id and j.get("type") == "mirror":
                job = j
                job_ever_seen = True
                break

        if job is None:
            # Job completed or was never created
            if poll_count < 3:
                # Wait a bit and retry - job might still be starting
                print(f"   {scsi_id}: Mirror job not found yet (poll {poll_count}), waiting...")
                continue
            if job_ever_seen:
                # Job existed at some point and is now gone - it completed
                print(f"   {scsi_id}: Mirror job completed automatically")
                return True
            else:
                # Job was never seen - it never started
                print(f"   {scsi_id}: ERROR: Mirror job never started! Job was never found in query-block-jobs.")
                print(f"   {scsi_id}: This may indicate a QEMU issue or incorrect drive configuration.")
                return False

        offset = job.get("offset", 0)
        length = job.get("len", 1)
        pct = 100.0 * offset / length if length > 0 else 0
        ready = job.get("ready", False)
        status = job.get("status", "unknown")

        print(f"   {scsi_id}: {pct:.1f}% ({offset/(1024**3):.1f}GB / {length/(1024**3):.1f}GB), ready={ready}")

        if ready:
            print(f"   {scsi_id}: Mirror job '{job_id}' is ready; completing switchover")
            break

        if status not in ("running", "paused"):
            raise RuntimeError(f"{scsi_id}: Mirror job entered unexpected status: {status!r}")

    else:
        raise RuntimeError(f"{scsi_id}: Mirror job did not become ready within timeout")

    # Complete job (live switchover)
    print(f"   {scsi_id}: block-job-complete on job '{job_id}'")
    resp = qmp.cmd({
        "execute": "block-job-complete",
        "arguments": {"device": job_id},
    })
    if "error" in resp:
        raise RuntimeError(f"{scsi_id}: block-job-complete error: {resp['error']}")

    # Wait for the mirror job to fully complete
    print(f"   {scsi_id}: Waiting for mirror job to complete...")
    for _ in range(60):
        time.sleep(1)
        check = qmp.cmd({"execute": "query-block-jobs"})
        still_exists = any(j.get("device") == job_id for j in check.get("return", []))
        if not still_exists:
            print(f"   {scsi_id}: Mirror job completed, disk switched to target")
            break
    else:
        print(f"   {scsi_id}: Warning: Timed out waiting for job completion")

    # After mirror completes with 'replaces':
    # - The target node (mirror-target-scsi0) has replaced the source node in the graph
    # - The throttle node (drive-scsi0) now points to the target
    # - The old source node tree is orphaned but still exists and holds file descriptors
    #
    # We need to delete the source node to release the file descriptor on the old device.
    # This matches how Proxmox does it in BlockJob.pm - they call detach() on the source node.
    if source_node_name:
        print(f"   {scsi_id}: Deleting orphaned source node '{source_node_name}' to release device...")

        # Recursively delete the source node and its children (like Proxmox's detach())
        nodes_to_delete = [source_node_name]

        # First, query the block nodes to find children
        named_resp = qmp.cmd({"execute": "query-named-block-nodes"})
        if "return" in named_resp:
            nodes_map = {n.get("node-name"): n for n in named_resp["return"]}

            # Find children of source node (file child)
            current = source_node_name
            while current and current in nodes_map:
                node = nodes_map[current]
                children = node.get("children", [])
                file_child = None
                for child in children:
                    if child.get("child") == "file":
                        file_child = child.get("node-name")
                        break
                if file_child and file_child not in nodes_to_delete:
                    nodes_to_delete.append(file_child)
                current = file_child

        # Delete nodes (parent first, children will be auto-deleted or we delete manually)
        for node_name in nodes_to_delete:
            del_resp = qmp.cmd({
                "execute": "blockdev-del",
                "arguments": {"node-name": node_name}
            })
            if "error" in del_resp:
                err_msg = del_resp.get("error", {}).get("desc", str(del_resp["error"]))
                # Node might already be gone (auto-deleted as child)
                if "Failed to find node" not in err_msg:
                    print(f"   {scsi_id}: Warning: Could not delete node '{node_name}': {err_msg}")
            else:
                print(f"   {scsi_id}: Deleted node '{node_name}'")

        print(f"   {scsi_id}: Source device should now be released")
    else:
        # Fallback: use blockdev-reopen if we don't know the source node
        print(f"   {scsi_id}: No source node tracked, using blockdev-reopen fallback...")
        throttle_group = f"throttle-{drive_name}"
        reopen_resp = qmp.cmd({
            "execute": "blockdev-reopen",
            "arguments": {
                "options": [{
                    "node-name": drive_name,
                    "driver": "throttle",
                    "throttle-group": throttle_group,
                    "file": target_node
                }]
            }
        })
        if "error" in reopen_resp:
            err_msg = reopen_resp.get("error", {}).get("desc", str(reopen_resp["error"]))
            print(f"   {scsi_id}: Warning: blockdev-reopen failed: {err_msg}")
        else:
            print(f"   {scsi_id}: blockdev-reopen success")

    print(f"   {scsi_id}: Disk switchover complete")
    return True

def rewrite_scsi_in_conf(
    conf_lines: List[str],
    scsi_id: str,
    dest_storage: str,
    lv_name: str,
) -> List[str]:
    """
    Rewrite the scsi_id line to use dest_storage:<lv_name>, preserving options.
    Called after successful mirror - always rewrites unless already correct.
    lv_name should be the actual LV name that was created (e.g., vm-108-disk-1).
    """
    new_first = f"{dest_storage}:{lv_name}"

    new_lines: List[str] = []
    changed = False

    for line in conf_lines:
        if not line.startswith(scsi_id + ":"):
            new_lines.append(line)
            continue

        after = line.split(":", 1)[1].strip()
        first, *rest_parts = after.split(",", 1)
        first = first.strip()
        rest_str = "," + rest_parts[0] if rest_parts else ""

        # Already correct storage syntax?
        if first == new_first:
            print(f"   {scsi_id}: already uses correct storage syntax ({first}), skipping rewrite")
            new_lines.append(line)
            continue

        # Rewrite to storage syntax
        new_line = f"{scsi_id}: {new_first}{rest_str}\n"
        print(f"   {scsi_id}: {first} -> {new_first}")
        new_lines.append(new_line)
        changed = True

    if not changed:
        print(f"   {scsi_id}: no change in config (already correct).")
        return conf_lines

    return new_lines

def live_mirror_all(vmid: int, dest_storage: str, scsi_filter: Optional[str]) -> None:
    status = get_vm_status(vmid)
    if status != "running":
        raise RuntimeError(f"VM {vmid} is not running (status: {status}); start it first")

    vgname = load_storage_vg(dest_storage)
    print(f"-> Destination storage '{dest_storage}' uses VG '{vgname}'")

    conf_lines = parse_vm_conf(vmid)
    all_scsi = list_scsi_disks(conf_lines)
    if not all_scsi:
        raise RuntimeError(f"VM {vmid} has no scsi disks in config")

    if scsi_filter:
        target_scsi = [s for s in all_scsi if s == scsi_filter]
        if not target_scsi:
            raise RuntimeError(f"{scsi_filter} not found in VM {vmid} config")
    else:
        target_scsi = all_scsi

    print(f"-> Disks to process: {', '.join(target_scsi)}")

    # QMP session (single)
    qmp_sock = f"/run/qemu-server/{vmid}.qmp"
    if not os.path.exists(qmp_sock):
        raise RuntimeError(f"QMP socket {qmp_sock} not found; is VM {vmid} running on this node?")
    print(f"-> Connecting to QMP: {qmp_sock}")
    qmp = QMPClient(qmp_sock)

    try:
        print("-> Negotiating qmp_capabilities")
        resp = qmp.cmd({"execute": "qmp_capabilities"})
        if "error" in resp:
            raise RuntimeError(f"qmp_capabilities error: {resp['error']}")

        for scsi_id in target_scsi:
            print(f"\n=== Processing {scsi_id} ===")
            conf_lines = parse_vm_conf(vmid)  # reload each time
            current_path = get_scsi_path(conf_lines, scsi_id)
            print(f"   {scsi_id}: current path: {current_path}")

            # If already storage syntax pointing to dest_storage, skip mirror+rewrite
            if ":" in current_path and not current_path.startswith("/dev/"):
                st_id, _ = current_path.split(":", 1)
                if st_id == dest_storage:
                    print(f"   {scsi_id}: already on storage '{dest_storage}', skipping")
                    continue

            # Create LV and perform mirror
            lv_path = ensure_lv_for_disk(vgname, vmid, scsi_id, current_path)

            # Extract LV name from path (e.g., /dev/nvme-tcp/vm-108-disk-1 -> vm-108-disk-1)
            lv_name = os.path.basename(lv_path)
            print(f"   {scsi_id}: Will use LV '{lv_name}' at {lv_path}")

            # Only perform mirror if source is different from target LV
            mirror_success = True
            if current_path != lv_path:
                mirror_success = mirror_one_disk(qmp, scsi_id, current_path, lv_path)
            else:
                print(f"   {scsi_id}: Source already points to target LV, skipping mirror")

            # Only rewrite config if mirror succeeded
            if mirror_success:
                conf_lines = parse_vm_conf(vmid)
                new_conf = rewrite_scsi_in_conf(conf_lines, scsi_id, dest_storage, lv_name)
                write_vm_conf(vmid, new_conf)
                print(f"   {scsi_id}: Config updated to use {dest_storage}:{lv_name}")
            else:
                print(f"   {scsi_id}: ERROR: Mirror failed! Config NOT updated. Manual intervention required.")
                raise RuntimeError(f"{scsi_id}: Mirror failed - config not updated to prevent data loss")

    finally:
        qmp.close()

    print(f"\n=== Completed successfully for VM {vmid}. Disks now mapped to storage '{dest_storage}' where applicable. ===")

if __name__ == "__main__":
    if os.geteuid() != 0:
        print("ERROR: must be run as root", file=sys.stderr)
        sys.exit(1)

    # CLI: 2 args => vmid dest_storage         (all scsi)
    #      3 args => vmid scsi_id dest_storage (one scsi)
    if len(sys.argv) not in (3, 4):
        print(f"Usage:\n  {sys.argv[0]} <vmid> <dest_storage>\n  {sys.argv[0]} <vmid> <scsi_id> <dest_storage>", file=sys.stderr)
        sys.exit(1)

    vmid = int(sys.argv[1])

    if len(sys.argv) == 3:
        scsi_filter = None
        dest_storage = sys.argv[2]
    else:
        scsi_filter = sys.argv[2]
        dest_storage = sys.argv[3]

    live_mirror_all(vmid, dest_storage, scsi_filter)