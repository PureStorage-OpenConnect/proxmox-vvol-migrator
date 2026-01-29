import { useState, useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { X, Server, HardDrive, Network, Cpu, AlertTriangle, Wifi, ShieldAlert } from 'lucide-react'
import { VM, NetworkOverride, getProxmoxNodes, getNetworks, getStorages, startMigration } from '../api'

// Map VMware SCSI controller types to Proxmox scsihw options
const VMWARE_TO_PROXMOX_SCSI: Record<string, string> = {
  'ParaVirtualSCSIController': 'pvscsi',
  'VirtualLsiLogicSASController': 'megasas',
  'VirtualLsiLogicController': 'lsi',
  'VirtualBusLogicController': 'lsi',
}

// All available Proxmox SCSI controller options
const PROXMOX_SCSI_OPTIONS = [
  { value: 'pvscsi', label: 'VMware Paravirtual (pvscsi)', description: 'Best for VMware migrations' },
  { value: 'virtio-scsi-single', label: 'VirtIO SCSI Single', description: 'Best for Linux with virtio drivers' },
  { value: 'virtio-scsi-pci', label: 'VirtIO SCSI Multi-queue', description: 'High performance Linux' },
  { value: 'megasas', label: 'LSI MegaRAID SAS', description: 'For LSI SAS controllers' },
  { value: 'lsi', label: 'LSI 53C895A', description: 'Legacy, broad compatibility' },
  { value: 'lsi53c810', label: 'LSI 53C810', description: 'Very old systems' },
]

// Friendly names for VMware controller types
const VMWARE_CONTROLLER_NAMES: Record<string, string> = {
  'ParaVirtualSCSIController': 'VMware Paravirtual (PVSCSI)',
  'VirtualLsiLogicSASController': 'LSI Logic SAS',
  'VirtualLsiLogicController': 'LSI Logic Parallel',
  'VirtualBusLogicController': 'BusLogic Parallel',
}

// Map VMware network adapter types to Proxmox
const VMWARE_TO_PROXMOX_NET: Record<string, string> = {
  'VirtualVmxnet3': 'vmxnet3',
  'VirtualVmxnet2': 'vmxnet3',
  'VirtualVmxnet': 'vmxnet3',
  'VirtualE1000': 'e1000',
  'VirtualE1000e': 'e1000',
  'VirtualPCNet32': 'virtio',
}

// Proxmox network adapter options
const PROXMOX_NET_OPTIONS = [
  { value: 'vmxnet3', label: 'VMware vmxnet3', description: 'Best for VMware migrations' },
  { value: 'virtio', label: 'VirtIO', description: 'Best performance for Linux' },
  { value: 'e1000', label: 'Intel E1000', description: 'Broad compatibility' },
  { value: 'rtl8139', label: 'Realtek RTL8139', description: 'Legacy, very old systems' },
]

// Friendly names for VMware network types
const VMWARE_NET_NAMES: Record<string, string> = {
  'VirtualVmxnet3': 'VMware vmxnet3',
  'VirtualVmxnet2': 'VMware vmxnet2',
  'VirtualVmxnet': 'VMware vmxnet',
  'VirtualE1000': 'Intel E1000',
  'VirtualE1000e': 'Intel E1000e',
  'VirtualPCNet32': 'AMD PCnet32',
}

interface MigrateModalProps {
  vm: VM
  onClose: () => void
  onSuccess: () => void
}

export default function MigrateModal({ vm, onClose, onSuccess }: MigrateModalProps) {
  const [targetNode, setTargetNode] = useState<string>('')
  const [targetNetwork, setTargetNetwork] = useState<string>('')
  const [targetStorage, setTargetStorage] = useState<string>('')
  const [autoSelectNode, setAutoSelectNode] = useState(true)
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [error, setError] = useState('')
  const [scsihw, setScsihw] = useState<string>('')
  const [overrideScsi, setOverrideScsi] = useState(false)
  const [overrideNetwork, setOverrideNetwork] = useState(false)
  const [networkOverrides, setNetworkOverrides] = useState<NetworkOverride[]>([])

  // Determine the default SCSI controller based on source VM
  const detectedScsiType = vm.scsi_controller || null
  const defaultProxmoxScsi = detectedScsiType
    ? (VMWARE_TO_PROXMOX_SCSI[detectedScsiType] || 'pvscsi')
    : 'pvscsi'

  // Compute default network settings based on source VM
  const getDefaultNetOverrides = (): NetworkOverride[] => {
    return vm.networks.map((net) => {
      const vmwareType = net.type || 'VirtualVmxnet3'
      const proxmoxType = VMWARE_TO_PROXMOX_NET[vmwareType] || 'virtio'
      return {
        adapter_type: proxmoxType,
        clone_mac: true,  // Default to cloning MAC addresses
      }
    })
  }

  useEffect(() => {
    if (!scsihw) {
      setScsihw(defaultProxmoxScsi)
    }
  }, [defaultProxmoxScsi, scsihw])

  // Initialize network overrides when VM changes
  useEffect(() => {
    if (networkOverrides.length === 0 && vm.networks.length > 0) {
      setNetworkOverrides(getDefaultNetOverrides())
    }
  }, [vm.networks])

  const { data: nodes } = useQuery({
    queryKey: ['proxmoxNodes'],
    queryFn: getProxmoxNodes,
  })

  const { data: networks } = useQuery({
    queryKey: ['networks', targetNode || nodes?.[0]?.name],
    queryFn: () => getNetworks(targetNode || nodes?.[0]?.name || ''),
    enabled: !!(targetNode || nodes?.[0]?.name),
  })

  const { data: storages } = useQuery({
    queryKey: ['storages', targetNode || nodes?.[0]?.name],
    queryFn: () => getStorages(targetNode || nodes?.[0]?.name || ''),
    enabled: !!(targetNode || nodes?.[0]?.name),
  })

  useEffect(() => {
    if (networks?.length && !targetNetwork) {
      const bridge = networks.find((n: any) => n.name === 'vmbr0') || networks[0]
      setTargetNetwork(bridge?.name || '')
    }
  }, [networks, targetNetwork])

  useEffect(() => {
    if (storages?.length && !targetStorage) {
      const lvm = storages.find((s: any) => s.type === 'lvm' || s.type === 'lvmthin') || storages[0]
      setTargetStorage(lvm?.name || '')
    }
  }, [storages, targetStorage])

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError('')
    setIsSubmitting(true)

    try {
      await startMigration({
        vmware_vm_moid: vm.moid,
        target_node: autoSelectNode ? undefined : targetNode,
        target_network: targetNetwork,
        target_storage: targetStorage,
        scsihw: scsihw,
        network_overrides: networkOverrides.length > 0 ? networkOverrides : undefined,
      })
      onSuccess()
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Failed to start migration')
    } finally {
      setIsSubmitting(false)
    }
  }

  // Helper to update a specific network override
  const updateNetworkOverride = (index: number, field: keyof NetworkOverride, value: string | boolean) => {
    setNetworkOverrides(prev => {
      const updated = [...prev]
      updated[index] = { ...updated[index], [field]: value }
      return updated
    })
  }

  const vvolDisks = vm.disks.filter(d => d.is_vvol)

  return (
    <div className="fixed inset-0 bg-gray-600 bg-opacity-50 flex items-center justify-center z-50">
      <div className="bg-white rounded-lg shadow-xl max-w-2xl w-full mx-4">
        <div className="flex items-center justify-between px-6 py-4 border-b">
          <h3 className="text-lg font-medium text-gray-900">Migrate VM: {vm.name}</h3>
          <button onClick={onClose} className="text-gray-400 hover:text-gray-500">
            <X className="h-6 w-6" />
          </button>
        </div>

        <form onSubmit={handleSubmit}>
          <div className="px-6 py-4 space-y-6">
            {error && (
              <div className="rounded-md bg-red-50 p-4">
                <p className="text-sm text-red-700">{error}</p>
              </div>
            )}

            {/* TPM Warning */}
            {vm.has_tpm && (
              <div className="rounded-md bg-amber-50 border border-amber-300 p-4">
                <div className="flex">
                  <ShieldAlert className="h-5 w-5 text-amber-600 flex-shrink-0" />
                  <div className="ml-3">
                    <h3 className="text-sm font-medium text-amber-800">
                      TPM Device Detected
                    </h3>
                    <div className="mt-2 text-sm text-amber-700">
                      <p>
                        This VM has a virtual TPM (vTPM) device. <strong>TPM keys cannot be migrated</strong> between
                        hypervisors by design - the Endorsement Key (EK) is intentionally non-migratable.
                      </p>
                      <p className="mt-2">
                        <strong>Impact:</strong>
                      </p>
                      <ul className="list-disc list-inside mt-1 space-y-1">
                        <li>BitLocker encryption will need to be suspended or recovered with recovery keys</li>
                        <li>Applications using TPM attestation will need to be re-enrolled</li>
                        <li>Windows 11 will require a new vTPM to be added in Proxmox after migration</li>
                      </ul>
                      <p className="mt-2 text-xs">
                        The vTPM device will <strong>not</strong> be included in the migration. You can add a new
                        vTPM in Proxmox after migration if needed.
                      </p>
                    </div>
                  </div>
                </div>
              </div>
            )}

            {/* VM Info */}
            <div className="bg-gray-50 rounded-lg p-4">
              <h4 className="text-sm font-medium text-gray-900 mb-2">Source VM Details</h4>
              <div className="grid grid-cols-2 gap-4 text-sm">
                <div><span className="text-gray-500">CPU:</span> {vm.cpu_count} vCPU</div>
                <div><span className="text-gray-500">Memory:</span> {(vm.memory_mb / 1024).toFixed(0)} GB</div>
                <div><span className="text-gray-500">Power:</span> {vm.power_state}</div>
                <div><span className="text-gray-500">Firmware:</span> {vm.firmware || 'BIOS'}</div>
                {vm.has_tpm && (
                  <div className="col-span-2">
                    <span className="text-gray-500">TPM:</span>
                    <span className="ml-1 inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-amber-100 text-amber-800">
                      <ShieldAlert className="h-3 w-3 mr-1" />
                      vTPM Present
                    </span>
                  </div>
                )}
              </div>
              <div className="mt-3">
                <span className="text-gray-500 text-sm">vVol Disks:</span>
                <ul className="mt-1 space-y-1">
                  {vvolDisks.map((disk, i) => (
                    <li key={i} className="text-sm flex items-center">
                      <HardDrive className="h-4 w-4 mr-2 text-gray-400" />
                      {disk.label} - {disk.size_gb.toFixed(0)} GB
                    </li>
                  ))}
                </ul>
              </div>
            </div>

            {/* SCSI Controller Configuration */}
            <div className="bg-blue-50 border border-blue-200 rounded-lg p-4">
              <h4 className="text-sm font-medium text-gray-900 mb-3 flex items-center">
                <Cpu className="h-4 w-4 mr-2 text-blue-600" />
                SCSI Controller Configuration
              </h4>

              {/* Display detected controller(s) */}
              {vm.scsi_controllers && vm.scsi_controllers.length > 0 ? (
                <div className="text-sm mb-3">
                  <span className="text-gray-600 font-medium">Detected Controller{vm.scsi_controllers.length > 1 ? 's' : ''}:</span>
                  <ul className="mt-1 space-y-1 ml-4">
                    {vm.scsi_controllers.map((ctrl, i) => (
                      <li key={i} className="text-sm text-gray-700">
                        <span className="font-mono text-xs bg-gray-100 px-1 rounded">Bus {ctrl.bus_number}</span>
                        {' '}{VMWARE_CONTROLLER_NAMES[ctrl.type] || ctrl.type}
                        {ctrl.bus_number === 0 && <span className="ml-2 text-xs text-blue-600">(primary)</span>}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : detectedScsiType ? (
                <div className="text-sm mb-3">
                  <span className="text-gray-600 font-medium">Detected Controller:</span>
                  <span className="ml-2 text-gray-700">{VMWARE_CONTROLLER_NAMES[detectedScsiType] || detectedScsiType}</span>
                </div>
              ) : (
                <div className="text-sm text-gray-500 mb-3">
                  No SCSI controller detected (will use default: VMware Paravirtual)
                </div>
              )}

              {/* Display mapped Proxmox controller */}
              <div className="text-sm mb-3 p-2 bg-white rounded border border-blue-100">
                <span className="text-gray-600">Proxmox Controller:</span>
                <span className="ml-2 font-medium text-blue-700">
                  {PROXMOX_SCSI_OPTIONS.find(o => o.value === scsihw)?.label || scsihw}
                </span>
              </div>

              {/* Override checkbox and dropdown */}
              <label className="flex items-center mb-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={overrideScsi}
                  onChange={(e) => {
                    setOverrideScsi(e.target.checked)
                    if (!e.target.checked) {
                      setScsihw(defaultProxmoxScsi)
                    }
                  }}
                  className="rounded border-gray-300 text-blue-600 focus:ring-blue-500"
                />
                <span className="ml-2 text-sm text-gray-700">Manually select SCSI controller type</span>
              </label>

              {overrideScsi && (
                <>
                  <select
                    value={scsihw}
                    onChange={(e) => setScsihw(e.target.value)}
                    className="mt-1 block w-full rounded-md border-gray-300 shadow-sm focus:border-blue-500 focus:ring-blue-500 sm:text-sm"
                  >
                    {PROXMOX_SCSI_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label} - {opt.description}
                      </option>
                    ))}
                  </select>

                  {scsihw !== defaultProxmoxScsi && (
                    <div className="mt-2 flex items-start p-2 bg-yellow-50 border border-yellow-200 rounded">
                      <AlertTriangle className="h-4 w-4 text-yellow-600 mr-2 flex-shrink-0 mt-0.5" />
                      <p className="text-xs text-yellow-700">
                        <strong>Warning:</strong> You've selected a different controller than auto-detected.
                        The VM may not boot if the guest OS doesn't have the required drivers.
                      </p>
                    </div>
                  )}
                </>
              )}
            </div>

            {/* Network Adapter Configuration */}
            <div className="bg-green-50 border border-green-200 rounded-lg p-4">
              <h4 className="text-sm font-medium text-gray-900 mb-3 flex items-center">
                <Wifi className="h-4 w-4 mr-2 text-green-600" />
                Network Adapter Configuration
              </h4>

              {/* Display detected adapters */}
              {vm.networks.length > 0 ? (
                <div className="text-sm mb-3">
                  <span className="text-gray-600 font-medium">Detected Adapter{vm.networks.length > 1 ? 's' : ''}:</span>
                  <ul className="mt-1 space-y-1 ml-4">
                    {vm.networks.map((net, i) => (
                      <li key={i} className="text-sm text-gray-700">
                        <span className="font-mono text-xs bg-gray-100 px-1 rounded">net{i}</span>
                        {' '}{net.label} - {VMWARE_NET_NAMES[net.type || ''] || net.type || 'Unknown'}
                        {net.mac_address && (
                          <span className="ml-2 text-xs text-gray-500">({net.mac_address})</span>
                        )}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : (
                <div className="text-sm text-gray-500 mb-3">
                  No network adapters detected
                </div>
              )}

              {/* Override checkbox */}
              <label className="flex items-center mb-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={overrideNetwork}
                  onChange={(e) => {
                    setOverrideNetwork(e.target.checked)
                    if (!e.target.checked) {
                      setNetworkOverrides(getDefaultNetOverrides())
                    }
                  }}
                  className="rounded border-gray-300 text-green-600 focus:ring-green-500"
                />
                <span className="ml-2 text-sm text-gray-700">Customize network adapter settings</span>
              </label>

              {overrideNetwork && vm.networks.length > 0 && (
                <div className="mt-3 space-y-3">
                  {vm.networks.map((net, i) => (
                    <div key={i} className="p-3 bg-white rounded border border-green-100">
                      <div className="text-sm font-medium text-gray-700 mb-2">
                        <span className="font-mono text-xs bg-gray-100 px-1 rounded">net{i}</span>
                        {' '}{net.label}
                        {net.mac_address && (
                          <span className="ml-2 text-xs text-gray-500">MAC: {net.mac_address}</span>
                        )}
                      </div>
                      <div className="grid grid-cols-2 gap-3">
                        <div>
                          <label className="block text-xs text-gray-500 mb-1">Adapter Type</label>
                          <select
                            value={networkOverrides[i]?.adapter_type || 'virtio'}
                            onChange={(e) => updateNetworkOverride(i, 'adapter_type', e.target.value)}
                            className="block w-full rounded-md border-gray-300 shadow-sm focus:border-green-500 focus:ring-green-500 sm:text-sm"
                          >
                            {PROXMOX_NET_OPTIONS.map((opt) => (
                              <option key={opt.value} value={opt.value}>
                                {opt.label}
                              </option>
                            ))}
                          </select>
                        </div>
                        <div>
                          <label className="block text-xs text-gray-500 mb-1">MAC Address</label>
                          <label className="flex items-center mt-1.5 cursor-pointer">
                            <input
                              type="checkbox"
                              checked={networkOverrides[i]?.clone_mac ?? true}
                              onChange={(e) => updateNetworkOverride(i, 'clone_mac', e.target.checked)}
                              className="rounded border-gray-300 text-green-600 focus:ring-green-500"
                            />
                            <span className="ml-2 text-sm text-gray-700">Clone MAC</span>
                          </label>
                        </div>
                      </div>
                      {networkOverrides[i] && !networkOverrides[i].clone_mac && (
                        <p className="mt-2 text-xs text-gray-500">
                          A new random MAC will be generated by Proxmox
                        </p>
                      )}
                    </div>
                  ))}
                </div>
              )}

              {!overrideNetwork && vm.networks.length > 0 && (
                <div className="text-sm text-gray-600 p-2 bg-white rounded border border-green-100">
                  <span className="text-gray-500">Default:</span> Clone MAC addresses, auto-detect adapter types
                </div>
              )}
            </div>

            {/* Target Node */}
            <div>
              <label className="flex items-center mb-2">
                <input
                  type="checkbox"
                  checked={autoSelectNode}
                  onChange={(e) => setAutoSelectNode(e.target.checked)}
                  className="rounded border-gray-300 text-blue-600 focus:ring-blue-500"
                />
                <span className="ml-2 text-sm text-gray-700">Auto-select least busy node</span>
              </label>
              {!autoSelectNode && (
                <select
                  value={targetNode}
                  onChange={(e) => setTargetNode(e.target.value)}
                  className="mt-1 block w-full rounded-md border-gray-300 shadow-sm focus:border-blue-500 focus:ring-blue-500 sm:text-sm"
                >
                  <option value="">Select a node...</option>
                  {nodes?.map((node) => (
                    <option key={node.name} value={node.name}>
                      {node.name} (CPU: {node.cpu_percent?.toFixed(0)}%, Mem: {node.mem_percent?.toFixed(0)}%)
                    </option>
                  ))}
                </select>
              )}
            </div>

            {/* Target Network */}
            <div>
              <label className="block text-sm font-medium text-gray-700">
                <Network className="h-4 w-4 inline mr-1" />
                Target Network
              </label>
              <select
                value={targetNetwork}
                onChange={(e) => setTargetNetwork(e.target.value)}
                className="mt-1 block w-full rounded-md border-gray-300 shadow-sm focus:border-blue-500 focus:ring-blue-500 sm:text-sm"
                required
              >
                {networks?.map((net: any) => (
                  <option key={net.name} value={net.name}>{net.name} ({net.type})</option>
                ))}
              </select>
            </div>

            {/* Target Storage */}
            <div>
              <label className="block text-sm font-medium text-gray-700">
                <Server className="h-4 w-4 inline mr-1" />
                Target Storage (for disk migration)
              </label>
              <select
                value={targetStorage}
                onChange={(e) => setTargetStorage(e.target.value)}
                className="mt-1 block w-full rounded-md border-gray-300 shadow-sm focus:border-blue-500 focus:ring-blue-500 sm:text-sm"
                required
              >
                {storages?.map((st: any) => (
                  <option key={st.name} value={st.name}>{st.name} ({st.type})</option>
                ))}
              </select>
            </div>
          </div>

          <div className="px-6 py-4 bg-gray-50 flex justify-end space-x-3 rounded-b-lg">
            <button type="button" onClick={onClose}
              className="px-4 py-2 border border-gray-300 rounded-md text-sm font-medium text-gray-700 hover:bg-gray-50">
              Cancel
            </button>
            <button type="submit" disabled={isSubmitting}
              className="px-4 py-2 border border-transparent rounded-md shadow-sm text-sm font-medium text-white bg-blue-600 hover:bg-blue-700 disabled:opacity-50">
              {isSubmitting ? 'Starting...' : 'Start Migration'}
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}

