"""Pure Storage FlashArray client."""
import os
from typing import Optional, List, Dict, Any
import urllib3

# Disable SSL warnings for self-signed certs
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

from ..config import settings

# Try to import Pure Storage SDK
try:
    import pypureclient
    from pypureclient.flasharray import Client as FlashArrayClient
    PURE_SDK_AVAILABLE = True
except ImportError:
    PURE_SDK_AVAILABLE = False


def get_setting(env_key: str, settings_attr: str, default=None):
    """Get setting from env (runtime) or settings (startup), with fallback."""
    return os.environ.get(env_key) or getattr(settings, settings_attr, default)


class PureStorageClient:
    """Client for Pure Storage FlashArray operations."""

    def __init__(
        self,
        host: Optional[str] = None,
        api_token: Optional[str] = None,
        verify_ssl: bool = False
    ):
        if not PURE_SDK_AVAILABLE:
            raise ImportError(
                "Pure Storage SDK not available. Install with: pip install py-pure-client"
            )

        self.host = host or get_setting("PURE_HOST", "pure_host")
        self.api_token = api_token or get_setting("PURE_API_TOKEN", "pure_api_token")
        self.verify_ssl = verify_ssl if verify_ssl else get_setting("PURE_VERIFY_SSL", "pure_verify_ssl", False)
        self._client = None
    
    def connect(self):
        """Establish connection to Pure FlashArray."""
        if self._client:
            return
        
        self._client = FlashArrayClient(
            target=self.host,
            api_token=self.api_token,
            verify_ssl=self.verify_ssl
        )
    
    def disconnect(self):
        """Disconnect from Pure FlashArray."""
        self._client = None
    
    def find_vvol_by_id(self, vvol_id: str) -> Optional[Dict[str, Any]]:
        """Find a vVol volume by its vVol ID using the PURE_VVOL_ID tag.

        Pure Storage stores vVol UUIDs as tags on volumes with key 'PURE_VVOL_ID'.
        This is the reliable way to map vCenter vVol IDs to Pure volumes.
        """
        self.connect()

        # The vvol_id from vCenter is like "rfc4122.6280d68f-e431-4f72-9fef-46648cb7e4e1"
        # Pure stores this exact value in the PURE_VVOL_ID tag

        # Query volumes with tags and filter by the vVol ID value
        # IMPORTANT: vVol tags are stored in the 'vasa-integration.purestorage.com' namespace
        try:
            # Get all volumes with their tags from the VASA integration namespace
            response = self._client.get_volumes_tags(namespaces=['vasa-integration.purestorage.com'])
            if response.status_code == 200 and response.items:
                for tag in response.items:
                    # Check if this is a PURE_VVOL_ID tag matching our vVol ID
                    if hasattr(tag, 'key') and tag.key == "PURE_VVOL_ID":
                        if hasattr(tag, 'value') and tag.value == vvol_id:
                            # Found the matching volume, get its details
                            vol_name = tag.resource.name if hasattr(tag, 'resource') else None
                            if vol_name:
                                vol_response = self._client.get_volumes(names=[vol_name])
                                if vol_response.status_code == 200 and vol_response.items:
                                    return self._volume_to_dict(vol_response.items[0])
        except Exception as e:
            print(f"Error querying volume tags: {e}")

        # Fallback: try searching by name patterns
        vvol_uuid = vvol_id
        if vvol_id.startswith("rfc4122."):
            vvol_uuid = vvol_id[8:]  # Remove "rfc4122." prefix

        try:
            response = self._client.get_volumes()
            if response.status_code == 200:
                for vol in response.items:
                    if vvol_uuid in vol.name or vvol_uuid.replace('-', '') in vol.name:
                        return self._volume_to_dict(vol)
        except Exception:
            pass

        return None
    
    def find_vvols_for_vm(self, vm_name: str) -> List[Dict[str, Any]]:
        """Find all vVol volumes associated with a VM."""
        self.connect()

        # vVols typically have VM name in the volume name
        response = self._client.get_volumes(filter=f"name='*{vm_name}*'")

        volumes = []
        if response.status_code == 200 and response.items:
            for vol in response.items:
                volumes.append(self._volume_to_dict(vol))

        return volumes

    def build_vvol_id_to_volume_map(self, vm_name: str) -> Dict[str, Dict[str, Any]]:
        """Build a mapping of vvol_id → volume for all vVols of a VM.

        This enables efficient matching of vCenter disks to Pure volumes
        while preserving the disk order from vCenter.

        Returns:
            Dict mapping vvol_id (from vCenter backingObjectId) to volume dict
        """
        self.connect()
        vvol_id_to_vol = {}

        # Step 1: Get all volumes for this VM by name
        vm_volumes = self.find_vvols_for_vm(vm_name)
        if not vm_volumes:
            return {}

        # Create a name -> volume dict for quick lookup
        name_to_vol = {v["name"]: v for v in vm_volumes}

        # Step 2: Get all PURE_VVOL_ID tags and build the mapping
        # IMPORTANT: vVol tags are stored in the 'vasa-integration.purestorage.com' namespace
        try:
            response = self._client.get_volumes_tags(namespaces=['vasa-integration.purestorage.com'])
            if response.status_code == 200 and response.items:
                for tag in response.items:
                    if hasattr(tag, 'key') and tag.key == "PURE_VVOL_ID":
                        vol_name = tag.resource.name if hasattr(tag, 'resource') else None
                        vvol_id = tag.value if hasattr(tag, 'value') else None

                        # Only include volumes that belong to this VM
                        if vol_name and vvol_id and vol_name in name_to_vol:
                            vvol_id_to_vol[vvol_id] = name_to_vol[vol_name]
        except Exception as e:
            print(f"Error building vvol_id mapping: {e}")

        return vvol_id_to_vol

    def _volume_name_exists(self, volume_name: str) -> bool:
        """Check if a volume with this name exists (active or destroyed)."""
        try:
            # Check active volumes
            response = self._client.get_volumes(names=[volume_name])
            if response.status_code == 200 and response.items:
                if list(response.items):
                    return True
            # Check destroyed volumes
            response = self._client.get_volumes(names=[volume_name], destroyed=True)
            if response.status_code == 200 and response.items:
                if list(response.items):
                    return True
        except Exception:
            pass
        return False

    def _get_unique_volume_name(self, base_name: str) -> tuple[str, bool]:
        """Get a unique volume name, adding a number suffix if needed.

        Returns (final_name, was_renamed).
        """
        if not self._volume_name_exists(base_name):
            return base_name, False

        # Name exists, find a unique one
        for i in range(1, 100):
            candidate = f"{base_name}-{i}"
            if not self._volume_name_exists(candidate):
                return candidate, True

        raise RuntimeError(f"Could not find unique name for volume {base_name}")

    def clone_volume(self, source_name: str, target_name: str) -> Dict[str, Any]:
        """Clone a volume.

        For pod volumes (format: pod::volume), clones to a local volume.
        The target_name should NOT include a pod prefix.

        Returns dict with volume info. If the name was changed due to conflict,
        'original_name' and 'renamed' keys will be set.
        """
        self.connect()

        # If target name has pod prefix, strip it (we want local clone)
        if "::" in target_name:
            target_name = target_name.split("::", 1)[1]

        # Get a unique name if needed
        original_name = target_name
        target_name, was_renamed = self._get_unique_volume_name(target_name)

        # Use VolumePost for creating new volume from source
        # The source reference needs the full name including pod prefix
        try:
            response = self._client.post_volumes(
                names=[target_name],
                volume=pypureclient.flasharray.VolumePost(
                    source=pypureclient.flasharray.Reference(name=source_name)
                )
            )
        except Exception as e:
            # Fallback: try with VolumePatch if VolumePost fails
            response = self._client.post_volumes(
                names=[target_name],
                volume=pypureclient.flasharray.VolumePatch(
                    source=pypureclient.flasharray.Reference(name=source_name)
                )
            )

        if response.status_code != 200:
            raise RuntimeError(f"Failed to clone volume: {response.errors}")

        # response.items is an iterator, need to convert to list
        items = list(response.items) if response.items else []
        if not items:
            raise RuntimeError("Clone succeeded but no volume returned")

        result = self._volume_to_dict(items[0])
        if was_renamed:
            result["renamed"] = True
            result["original_name"] = original_name
        return result
    
    def attach_volume_to_host_group(self, volume_name: str, host_group: str) -> Dict[str, Any]:
        """Attach a volume to a host group."""
        self.connect()
        
        response = self._client.post_connections(
            host_group_names=[host_group],
            volume_names=[volume_name]
        )
        
        if response.status_code != 200:
            raise RuntimeError(f"Failed to attach volume to host group: {response.errors}")
        
        return {"volume": volume_name, "host_group": host_group, "status": "connected"}
    
    def detach_volume_from_host_group(self, volume_name: str, host_group: str) -> bool:
        """Detach a volume from a host group."""
        self.connect()
        
        response = self._client.delete_connections(
            host_group_names=[host_group],
            volume_names=[volume_name]
        )
        
        return response.status_code == 200
    
    def delete_volume(self, volume_name: str, eradicate: bool = False) -> bool:
        """Delete a volume. If eradicate=True, also eradicate from deleted items."""
        self.connect()
        
        # First, destroy the volume
        response = self._client.patch_volumes(
            names=[volume_name],
            volume=pypureclient.flasharray.VolumePatch(destroyed=True)
        )
        
        if response.status_code != 200:
            return False
        
        if eradicate:
            response = self._client.delete_volumes(names=[volume_name])
            return response.status_code == 200
        
        return True
    
    def get_volume_wwn(self, volume_name: str) -> Optional[Dict[str, str]]:
        """Get the WWN/serial for a volume by querying the array directly.

        Returns dict with 'serial' and 'wwn' keys, or None if not found.
        """
        self.connect()

        response = self._client.get_volumes(names=[volume_name])

        items = list(response.items) if response.items else []
        if response.status_code == 200 and items:
            vol = items[0]
            serial = vol.serial
            wwn = f"3624a9370{serial.lower()}" if serial else None
            return {"serial": serial, "wwn": wwn}

        return None
    
    def list_host_groups(self) -> List[Dict[str, Any]]:
        """List all host groups."""
        self.connect()
        
        response = self._client.get_host_groups()
        
        groups = []
        if response.status_code == 200 and response.items:
            for hg in response.items:
                groups.append({"name": hg.name, "host_count": hg.host_count})
        
        return groups
    
    def _volume_to_dict(self, vol) -> Dict[str, Any]:
        """Convert volume object to dictionary."""
        return {
            "name": vol.name,
            "size": vol.provisioned,
            "size_gb": vol.provisioned / (1024**3) if vol.provisioned else 0,
            "serial": vol.serial,
            "wwn": f"3624a9370{vol.serial.lower()}" if vol.serial else None,
            "created": str(vol.created) if hasattr(vol, "created") else None,
        }

