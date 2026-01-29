import axios from 'axios'

const api = axios.create({
  baseURL: '/api',
})

// Add auth token to requests
api.interceptors.request.use((config) => {
  const token = localStorage.getItem('token')
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

// Handle 401 responses
api.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error.response?.status === 401) {
      localStorage.removeItem('token')
      window.location.href = '/login'
    }
    return Promise.reject(error)
  }
)

export interface ScsiController {
  type: string
  key: number
  bus_number: number
}

export interface NetworkAdapter {
  label: string
  network_name?: string
  mac_address?: string
  type?: string  // VMware adapter type (e.g., VirtualVmxnet3, VirtualE1000)
}

export interface NetworkOverride {
  adapter_type: string  // Proxmox adapter type (e.g., vmxnet3, virtio, e1000)
  clone_mac: boolean
}

export interface VM {
  name: string
  moid: string
  power_state: string
  cpu_count: number
  memory_mb: number
  has_vvols: boolean
  has_tpm?: boolean  // Whether VM has a vTPM device
  firmware?: string
  scsi_controller?: string  // Primary controller type
  scsi_controllers?: ScsiController[]  // All controllers
  disks: Array<{
    label: string
    size_gb: number
    is_vvol: boolean
    vvol_id?: string
  }>
  networks: NetworkAdapter[]
}

export interface ProxmoxNode {
  name: string
  status: string
  cpu_percent?: number
  mem_percent?: number
}

export interface DiskMapping {
  disk_index: number
  disk_label: string
  disk_size: number
  vvol_id: string
  source_volume: string | null
  match_method: 'vvol_id' | 'size' | 'not_found'
}

export interface PendingApprovalData {
  reason: string
  message: string
  disk_mappings: DiskMapping[]
  size_matched_count: number
}

export interface MigrationJob {
  id: number
  vm_name: string
  vmware_vm_id: string
  proxmox_vmid?: number
  proxmox_node?: string
  status: string
  current_step?: string
  progress: number
  error_message?: string
  created_at: string
  updated_at: string
  completed_at?: string
  pending_approval_data?: PendingApprovalData
}

export interface JobLog {
  id: number
  timestamp: string
  level: string
  message: string
}

// Auth
export const login = async (username: string, password: string) => {
  const formData = new FormData()
  formData.append('username', username)
  formData.append('password', password)
  const response = await api.post('/auth/token', formData)
  return response.data
}

export const register = async (username: string, password: string) => {
  const response = await api.post('/auth/register', { username, password })
  return response.data
}

export const getAuthStatus = async () => {
  const response = await api.get('/auth/status')
  return response.data
}

export const getCurrentUser = async () => {
  const response = await api.get('/auth/me')
  return response.data
}

// vCenter
export const getVMsWithVVols = async (): Promise<VM[]> => {
  const response = await api.get('/vcenter/vms')
  return response.data
}

export const getVM = async (moid: string): Promise<VM> => {
  const response = await api.get(`/vcenter/vms/${moid}`)
  return response.data
}

// Proxmox
export const getProxmoxNodes = async (): Promise<ProxmoxNode[]> => {
  const response = await api.get('/proxmox/nodes')
  return response.data
}

export const getNetworks = async (node: string) => {
  const response = await api.get(`/proxmox/nodes/${node}/networks`)
  return response.data
}

export const getStorages = async (node: string) => {
  const response = await api.get(`/proxmox/nodes/${node}/storages`)
  return response.data
}

// Migrations
export const getMigrations = async (): Promise<MigrationJob[]> => {
  const response = await api.get('/migrations/')
  return response.data
}

export const getMigration = async (id: number): Promise<MigrationJob> => {
  const response = await api.get(`/migrations/${id}`)
  return response.data
}

export const getMigrationLogs = async (id: number): Promise<JobLog[]> => {
  const response = await api.get(`/migrations/${id}/logs`)
  return response.data
}

export const startMigration = async (params: {
  vmware_vm_moid: string
  target_node?: string
  target_network: string
  target_storage: string
  scsihw?: string  // Optional override for SCSI controller type
  network_overrides?: NetworkOverride[]  // Optional overrides for each network adapter
}) => {
  const response = await api.post('/migrations/', params)
  return response.data
}

export const cancelMigration = async (id: number) => {
  const response = await api.post(`/migrations/${id}/cancel`)
  return response.data
}

export const restartMigration = async (id: number) => {
  const response = await api.post(`/migrations/${id}/restart`)
  return response.data
}

export interface CleanupOptions {
  delete_volumes: boolean
  restart_source_vm: boolean
}

export const cleanupMigration = async (id: number, options: CleanupOptions) => {
  const response = await api.post(`/migrations/${id}/cleanup`, options)
  return response.data
}

export const approveMigration = async (id: number): Promise<MigrationJob> => {
  const response = await api.post(`/migrations/${id}/approve`)
  return response.data
}

export const rejectMigration = async (id: number) => {
  const response = await api.post(`/migrations/${id}/reject`)
  return response.data
}

// Settings
export const getConnectionStatus = async () => {
  const response = await api.get('/settings/connections')
  return response.data
}

export default api

