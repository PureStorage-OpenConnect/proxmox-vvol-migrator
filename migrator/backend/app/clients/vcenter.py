"""vCenter client for VMware operations."""
import ssl
import os
import atexit
from typing import Optional, List, Dict, Any
from pyVim.connect import SmartConnect, Disconnect
from pyVmomi import vim

from ..config import settings


def get_setting(env_key: str, settings_attr: str, default=None):
    """Get setting from env (runtime) or settings (startup), with fallback."""
    return os.environ.get(env_key) or getattr(settings, settings_attr, default)


class VCenterClient:
    """Client for vCenter API operations."""

    def __init__(
        self,
        host: Optional[str] = None,
        user: Optional[str] = None,
        password: Optional[str] = None,
        verify_ssl: bool = False
    ):
        self.host = host or get_setting("VCENTER_HOST", "vcenter_host")
        self.user = user or get_setting("VCENTER_USER", "vcenter_user")
        self.password = password or get_setting("VCENTER_PASSWORD", "vcenter_password")
        self.verify_ssl = verify_ssl if verify_ssl else get_setting("VCENTER_VERIFY_SSL", "vcenter_verify_ssl", False)
        self._si = None
        self._content = None
    
    def connect(self):
        """Establish connection to vCenter."""
        if self._si:
            return
        
        context = None
        if not self.verify_ssl:
            context = ssl._create_unverified_context()
        
        self._si = SmartConnect(
            host=self.host,
            user=self.user,
            pwd=self.password,
            sslContext=context
        )
        atexit.register(Disconnect, self._si)
        self._content = self._si.RetrieveContent()
    
    def disconnect(self):
        """Disconnect from vCenter."""
        if self._si:
            Disconnect(self._si)
            self._si = None
            self._content = None
    
    def _get_container_view(self, obj_type: list, container=None):
        """Get a container view for object types."""
        if not container:
            container = self._content.rootFolder
        return self._content.viewManager.CreateContainerView(container, obj_type, True)
    
    def list_vms_with_vvols(self) -> List[Dict[str, Any]]:
        """List all VMs that have vVol datastores."""
        self.connect()
        
        vms = []
        container = self._get_container_view([vim.VirtualMachine])
        
        for vm in container.view:
            try:
                vm_info = self._extract_vm_info(vm)
                if vm_info and vm_info.get("has_vvols"):
                    vms.append(vm_info)
            except Exception as e:
                # Skip VMs we can't read
                continue
        
        container.Destroy()
        return vms
    
    def _extract_vm_info(self, vm: vim.VirtualMachine) -> Optional[Dict[str, Any]]:
        """Extract VM information including vVol disk details."""
        if vm.config is None:
            return None

        config = vm.config
        runtime = vm.runtime

        disks = []
        has_vvols = False

        for device in config.hardware.device:
            if isinstance(device, vim.vm.device.VirtualDisk):
                backing = device.backing
                disk_info = {
                    "label": device.deviceInfo.label,
                    "size_gb": device.capacityInBytes / (1024**3),
                    "key": device.key,
                }

                # Check for vVol backing
                if hasattr(backing, "backingObjectId") and backing.backingObjectId:
                    disk_info["vvol_id"] = backing.backingObjectId
                    disk_info["is_vvol"] = True
                    has_vvols = True

                    # Extract datastore info for vVol
                    if hasattr(backing, "datastore") and backing.datastore:
                        ds = backing.datastore
                        disk_info["datastore_name"] = ds.name
                        # Check if this is a Pure Storage vVol datastore
                        if hasattr(ds, "info") and hasattr(ds.info, "vvolDS"):
                            vvol_info = ds.info.vvolDS
                            if hasattr(vvol_info, "storageArray"):
                                for sa in vvol_info.storageArray:
                                    disk_info["storage_array"] = sa.name if hasattr(sa, "name") else str(sa)

                    # Try to get the backing file name which may contain volume info
                    if hasattr(backing, "fileName"):
                        disk_info["file_name"] = backing.fileName
                        # Parse vVol file name format: [datastore] vvol://...
                        # or [ds] rfc4122.uuid/vm-name.vmdk
                        file_name = backing.fileName
                        if "vvol://" in file_name or "rfc4122" in file_name:
                            disk_info["vvol_path"] = file_name
                else:
                    disk_info["is_vvol"] = False
                    if hasattr(backing, "fileName"):
                        disk_info["file_name"] = backing.fileName

                disks.append(disk_info)
        
        # Get network info
        networks = []
        for device in config.hardware.device:
            if isinstance(device, vim.vm.device.VirtualEthernetCard):
                net_info = {
                    "label": device.deviceInfo.label,
                    "mac_address": device.macAddress,
                    "type": type(device).__name__,
                }
                if hasattr(device.backing, "network") and device.backing.network:
                    net_info["network_name"] = device.backing.network.name
                elif hasattr(device.backing, "port"):
                    net_info["network_name"] = f"DVS-{device.backing.port.portgroupKey}"
                networks.append(net_info)
        
        # Get SCSI controller type(s)
        # VMware SCSI controller types:
        #   - VirtualLsiLogicController (LSI Logic Parallel)
        #   - VirtualLsiLogicSASController (LSI Logic SAS)
        #   - VirtualBusLogicController (BusLogic Parallel)
        #   - ParaVirtualSCSIController (VMware Paravirtual SCSI)
        scsi_controllers = []
        for device in config.hardware.device:
            device_type = type(device).__name__
            if "SCSIController" in device_type or "ParaVirtual" in device_type:
                controller_info = {
                    "type": device_type,
                    "key": device.key,
                    "bus_number": getattr(device, "busNumber", 0),
                }
                scsi_controllers.append(controller_info)

        # Determine primary SCSI controller type (usually bus 0)
        primary_scsi_type = None
        if scsi_controllers:
            # Sort by bus number and take the first one
            scsi_controllers.sort(key=lambda x: x.get("bus_number", 0))
            primary_scsi_type = scsi_controllers[0]["type"]

        # Get firmware type (bios or efi)
        firmware = "bios"  # default
        if hasattr(config, "firmware"):
            firmware = str(config.firmware).lower()  # "bios" or "efi"

        # Get boot options (for UEFI secure boot)
        secure_boot = False
        if hasattr(config, "bootOptions") and config.bootOptions:
            if hasattr(config.bootOptions, "efiSecureBootEnabled"):
                secure_boot = config.bootOptions.efiSecureBootEnabled

        # Detect TPM device
        # VMware vTPM is represented as vim.vm.device.VirtualTPM
        has_tpm = False
        for device in config.hardware.device:
            device_type = type(device).__name__
            if device_type == "VirtualTPM" or "TPM" in device_type:
                has_tpm = True
                break

        return {
            "name": vm.name,
            "moid": vm._moId,
            "power_state": str(runtime.powerState),
            "cpu_count": config.hardware.numCPU,
            "memory_mb": config.hardware.memoryMB,
            "guest_id": config.guestId,
            "firmware": firmware,
            "secure_boot": secure_boot,
            "has_vvols": has_vvols,
            "has_tpm": has_tpm,
            "disks": disks,
            "networks": networks,
            "scsi_controller": primary_scsi_type,
            "scsi_controllers": scsi_controllers,
        }
    
    def get_vm_by_moid(self, moid: str) -> Optional[Dict[str, Any]]:
        """Get a specific VM by its managed object ID."""
        self.connect()
        
        container = self._get_container_view([vim.VirtualMachine])
        for vm in container.view:
            if vm._moId == moid:
                info = self._extract_vm_info(vm)
                container.Destroy()
                return info
        container.Destroy()
        return None
    
    def shutdown_vm(self, moid: str, force: bool = False) -> bool:
        """Shutdown a VM. Returns True if successful."""
        self.connect()
        
        vm = self._get_vm_object(moid)
        if not vm:
            raise ValueError(f"VM with moid {moid} not found")
        
        if vm.runtime.powerState == vim.VirtualMachinePowerState.poweredOff:
            return True
        
        if force:
            task = vm.PowerOff()
        else:
            vm.ShutdownGuest()
            # Guest shutdown is async and doesn't return a task
            return True
        
        # Wait for power off task
        while task.info.state not in [vim.TaskInfo.State.success, vim.TaskInfo.State.error]:
            pass
        
        return task.info.state == vim.TaskInfo.State.success

    def power_on_vm(self, moid: str) -> bool:
        """Power on a VM. Returns True if successful."""
        self.connect()

        vm = self._get_vm_object(moid)
        if not vm:
            raise ValueError(f"VM with moid {moid} not found")

        if vm.runtime.powerState == vim.VirtualMachinePowerState.poweredOn:
            return True

        task = vm.PowerOn()

        # Wait for power on task
        while task.info.state not in [vim.TaskInfo.State.success, vim.TaskInfo.State.error]:
            pass

        return task.info.state == vim.TaskInfo.State.success

    def _get_vm_object(self, moid: str) -> Optional[vim.VirtualMachine]:
        """Get VM object by moid."""
        container = self._get_container_view([vim.VirtualMachine])
        for vm in container.view:
            if vm._moId == moid:
                container.Destroy()
                return vm
        container.Destroy()
        return None

    def get_vvol_storage_info(self, moid: str) -> List[Dict[str, Any]]:
        """Get detailed vVol storage information for a VM from VASA/Pure plugin.

        This extracts the Pure Storage volume names by querying the
        storage profile and vVol config info.
        """
        self.connect()

        vm = self._get_vm_object(moid)
        if not vm:
            return []

        vvol_info = []

        for device in vm.config.hardware.device:
            if not isinstance(device, vim.vm.device.VirtualDisk):
                continue

            backing = device.backing
            if not (hasattr(backing, "backingObjectId") and backing.backingObjectId):
                continue

            disk_data = {
                "label": device.deviceInfo.label,
                "vvol_id": backing.backingObjectId,
                "size_gb": device.capacityInBytes / (1024**3),
                "key": device.key,
            }

            # Get datastore info
            if hasattr(backing, "datastore") and backing.datastore:
                ds = backing.datastore
                disk_data["datastore_name"] = ds.name
                disk_data["datastore_type"] = ds.summary.type if hasattr(ds.summary, "type") else None

                # For vVol datastores, try to get the storage container info
                if hasattr(ds, "info"):
                    ds_info = ds.info
                    # VVol datastores have vvolDS property
                    if hasattr(ds_info, "vvolDS") and ds_info.vvolDS:
                        vvol_ds = ds_info.vvolDS
                        if hasattr(vvol_ds, "storageArray"):
                            arrays = []
                            for arr in vvol_ds.storageArray:
                                arr_info = {"uuid": arr.uuid if hasattr(arr, "uuid") else None}
                                if hasattr(arr, "name"):
                                    arr_info["name"] = arr.name
                                if hasattr(arr, "vendorId"):
                                    arr_info["vendor"] = arr.vendorId
                                arrays.append(arr_info)
                            disk_data["storage_arrays"] = arrays

            # Get file name which may contain the vVol path
            if hasattr(backing, "fileName"):
                disk_data["file_name"] = backing.fileName

            vvol_info.append(disk_data)

        return vvol_info

