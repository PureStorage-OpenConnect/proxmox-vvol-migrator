import { useState, useEffect } from 'react'
import { Save, CheckCircle, XCircle, Loader2, RefreshCw } from 'lucide-react'
import api from '../api'

interface ConnectionStatus {
  vcenter: { connected: boolean; error?: string }
  pure: { connected: boolean; error?: string }
  proxmox: { connected: boolean; error?: string }
}

interface HostGroup {
  name: string
  host_count: number
}

export default function Settings() {
  const [vcenter, setVcenter] = useState({ host: '', username: '', password: '' })
  const [pure, setPure] = useState({ host: '', api_token: '', host_group: '' })
  const [proxmox, setProxmox] = useState({ host: '', username: '', password: '', ssh_host: '', ssh_user: '', ssh_password: '' })
  const [status, setStatus] = useState<ConnectionStatus | null>(null)
  const [saving, setSaving] = useState<string | null>(null)
  const [message, setMessage] = useState<{ type: 'success' | 'error'; text: string } | null>(null)
  const [hostGroups, setHostGroups] = useState<HostGroup[]>([])
  const [loadingHostGroups, setLoadingHostGroups] = useState(false)

  useEffect(() => {
    loadSettings()
    loadCurrentValues()
  }, [])

  // Load host groups when Pure is connected
  useEffect(() => {
    if (status?.pure?.connected) {
      loadHostGroups()
    }
  }, [status?.pure?.connected])

  const loadSettings = async () => {
    try {
      const res = await api.get('/settings/connections')
      setStatus(res.data)
    } catch (err) {
      console.error('Failed to load settings', err)
    }
  }

  const loadCurrentValues = async () => {
    try {
      const res = await api.get('/settings/current')
      const data = res.data
      setVcenter(prev => ({ ...prev, host: data.vcenter.host, username: data.vcenter.username }))
      setPure(prev => ({ ...prev, host: data.pure.host, host_group: data.pure.host_group || '' }))
      setProxmox(prev => ({
        ...prev,
        host: data.proxmox.host,
        username: data.proxmox.username,
        ssh_host: data.proxmox.ssh_host,
        ssh_user: data.proxmox.ssh_user,
        ssh_password: '',  // Never load password, always require re-entry
      }))
    } catch (err) {
      console.error('Failed to load current values', err)
    }
  }

  const loadHostGroups = async () => {
    setLoadingHostGroups(true)
    try {
      const res = await api.get('/settings/pure/host-groups')
      if (res.data.host_groups) {
        setHostGroups(res.data.host_groups)
      }
    } catch (err) {
      console.error('Failed to load host groups', err)
    } finally {
      setLoadingHostGroups(false)
    }
  }

  const saveVcenter = async () => {
    setSaving('vcenter')
    setMessage(null)
    try {
      await api.post('/settings/vcenter', vcenter)
      setMessage({ type: 'success', text: 'vCenter settings saved' })
      setVcenter({ ...vcenter, password: '' })
      loadSettings()
    } catch (err: any) {
      setMessage({ type: 'error', text: err.response?.data?.detail || 'Failed to save' })
    } finally {
      setSaving(null)
    }
  }

  const savePure = async () => {
    setSaving('pure')
    setMessage(null)
    try {
      await api.post('/settings/pure', pure)
      setMessage({ type: 'success', text: 'Pure Storage settings saved' })
      setPure({ ...pure, api_token: '' })
      loadSettings()
    } catch (err: any) {
      setMessage({ type: 'error', text: err.response?.data?.detail || 'Failed to save' })
    } finally {
      setSaving(null)
    }
  }

  const saveProxmox = async () => {
    setSaving('proxmox')
    setMessage(null)
    try {
      await api.post('/settings/proxmox', proxmox)
      setMessage({ type: 'success', text: 'Proxmox settings saved' })
      setProxmox({ ...proxmox, password: '' })
      loadSettings()
    } catch (err: any) {
      setMessage({ type: 'error', text: err.response?.data?.detail || 'Failed to save' })
    } finally {
      setSaving(null)
    }
  }

  const StatusBadge = ({ connected, error }: { connected: boolean; error?: string }) => (
    <div className={`flex items-center text-sm ${connected ? 'text-green-600' : 'text-red-600'}`}>
      {connected ? <CheckCircle className="h-4 w-4 mr-1" /> : <XCircle className="h-4 w-4 mr-1" />}
      {connected ? 'Connected' : error || 'Not connected'}
    </div>
  )

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-bold text-gray-900">Settings</h1>

      {message && (
        <div className={`p-4 rounded-md ${message.type === 'success' ? 'bg-green-50 text-green-700' : 'bg-red-50 text-red-700'}`}>
          {message.text}
        </div>
      )}

      {/* vCenter */}
      <div className="bg-white shadow rounded-lg p-6">
        <div className="flex justify-between items-center mb-4">
          <h2 className="text-lg font-medium">vCenter</h2>
          {status && <StatusBadge {...status.vcenter} />}
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          <input type="text" placeholder="Host (e.g., vcenter.local)" value={vcenter.host}
            onChange={(e) => setVcenter({ ...vcenter, host: e.target.value })}
            className="border rounded-md px-3 py-2" />
          <input type="text" placeholder="Username" value={vcenter.username}
            onChange={(e) => setVcenter({ ...vcenter, username: e.target.value })}
            className="border rounded-md px-3 py-2" />
          <input type="password" placeholder="Password" value={vcenter.password}
            onChange={(e) => setVcenter({ ...vcenter, password: e.target.value })}
            className="border rounded-md px-3 py-2" />
        </div>
        <button onClick={saveVcenter} disabled={saving === 'vcenter'}
          className="mt-4 inline-flex items-center px-4 py-2 bg-blue-600 text-white rounded-md hover:bg-blue-700 disabled:opacity-50">
          {saving === 'vcenter' ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <Save className="h-4 w-4 mr-2" />}
          Save vCenter
        </button>
      </div>

      {/* Pure Storage */}
      <div className="bg-white shadow rounded-lg p-6">
        <div className="flex justify-between items-center mb-4">
          <h2 className="text-lg font-medium">Pure Storage</h2>
          {status && <StatusBadge {...status.pure} />}
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
          <input type="text" placeholder="Host (e.g., pure.local)" value={pure.host}
            onChange={(e) => setPure({ ...pure, host: e.target.value })}
            className="border rounded-md px-3 py-2" />
          <input type="password" placeholder="API Token" value={pure.api_token}
            onChange={(e) => setPure({ ...pure, api_token: e.target.value })}
            className="border rounded-md px-3 py-2" />
        </div>
        <div className="flex items-center gap-2">
          <label className="text-sm font-medium text-gray-700">Proxmox Host Group:</label>
          <select
            value={pure.host_group}
            onChange={(e) => setPure({ ...pure, host_group: e.target.value })}
            className="border rounded-md px-3 py-2 flex-1"
          >
            <option value="">Select a host group...</option>
            {hostGroups.map((hg) => (
              <option key={hg.name} value={hg.name}>
                {hg.name} ({hg.host_count} hosts)
              </option>
            ))}
          </select>
          <button
            onClick={loadHostGroups}
            disabled={loadingHostGroups || !status?.pure?.connected}
            className="inline-flex items-center px-3 py-2 border rounded-md hover:bg-gray-50 disabled:opacity-50"
            title="Refresh host groups"
          >
            <RefreshCw className={`h-4 w-4 ${loadingHostGroups ? 'animate-spin' : ''}`} />
          </button>
        </div>
        {pure.host_group && (
          <p className="mt-2 text-sm text-gray-500">
            Current: <span className="font-medium">{pure.host_group}</span>
          </p>
        )}
        <button onClick={savePure} disabled={saving === 'pure'}
          className="mt-4 inline-flex items-center px-4 py-2 bg-blue-600 text-white rounded-md hover:bg-blue-700 disabled:opacity-50">
          {saving === 'pure' ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <Save className="h-4 w-4 mr-2" />}
          Save Pure Storage
        </button>
      </div>

      {/* Proxmox */}
      <div className="bg-white shadow rounded-lg p-6">
        <div className="flex justify-between items-center mb-4">
          <h2 className="text-lg font-medium">Proxmox</h2>
          {status && <StatusBadge {...status.proxmox} />}
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4 mb-4">
          <input type="text" placeholder="API Host (e.g., proxmox.local:8006)" value={proxmox.host}
            onChange={(e) => setProxmox({ ...proxmox, host: e.target.value })}
            className="border rounded-md px-3 py-2" />
          <input type="text" placeholder="Username (e.g., root@pam)" value={proxmox.username}
            onChange={(e) => setProxmox({ ...proxmox, username: e.target.value })}
            className="border rounded-md px-3 py-2" />
          <input type="password" placeholder="Password" value={proxmox.password}
            onChange={(e) => setProxmox({ ...proxmox, password: e.target.value })}
            className="border rounded-md px-3 py-2" />
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          <input type="text" placeholder="SSH Host (e.g., proxmox-01)" value={proxmox.ssh_host}
            onChange={(e) => setProxmox({ ...proxmox, ssh_host: e.target.value })}
            className="border rounded-md px-3 py-2" />
          <input type="text" placeholder="SSH User (e.g., root)" value={proxmox.ssh_user}
            onChange={(e) => setProxmox({ ...proxmox, ssh_user: e.target.value })}
            className="border rounded-md px-3 py-2" />
          <input type="password" placeholder="SSH Password (if different from API)" value={proxmox.ssh_password}
            onChange={(e) => setProxmox({ ...proxmox, ssh_password: e.target.value })}
            className="border rounded-md px-3 py-2" />
        </div>
        <button onClick={saveProxmox} disabled={saving === 'proxmox'}
          className="mt-4 inline-flex items-center px-4 py-2 bg-blue-600 text-white rounded-md hover:bg-blue-700 disabled:opacity-50">
          {saving === 'proxmox' ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <Save className="h-4 w-4 mr-2" />}
          Save Proxmox
        </button>
      </div>
    </div>
  )
}

