import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { Play, RefreshCw, CheckCircle, XCircle, Clock, Loader } from 'lucide-react'
import { getVMsWithVVols, getMigrations, VM, MigrationJob } from '../api'
import MigrateModal from '../components/MigrateModal'

export default function Dashboard() {
  const [selectedVM, setSelectedVM] = useState<VM | null>(null)

  const { data: vms, isLoading: vmsLoading, refetch: refetchVMs } = useQuery({
    queryKey: ['vms'],
    queryFn: getVMsWithVVols,
  })

  const { data: migrations, isLoading: migrationsLoading, refetch: refetchMigrations } = useQuery({
    queryKey: ['migrations'],
    queryFn: getMigrations,
    refetchInterval: 5000, // Poll every 5 seconds
  })

  const getStatusIcon = (status: string) => {
    switch (status) {
      case 'completed':
        return <CheckCircle className="h-5 w-5 text-green-500" />
      case 'failed':
        return <XCircle className="h-5 w-5 text-red-500" />
      case 'running':
        return <Loader className="h-5 w-5 text-blue-500 animate-spin" />
      default:
        return <Clock className="h-5 w-5 text-gray-500" />
    }
  }

  return (
    <div className="space-y-6">
      {/* VMware VMs Section */}
      <div className="bg-white shadow rounded-lg">
        <div className="px-4 py-5 sm:px-6 flex justify-between items-center">
          <div>
            <h3 className="text-lg leading-6 font-medium text-gray-900">
              VMware VMs with vVols
            </h3>
            <p className="mt-1 text-sm text-gray-500">
              Select a VM to migrate to Proxmox
            </p>
          </div>
          <button
            onClick={() => refetchVMs()}
            className="inline-flex items-center px-3 py-2 border border-gray-300 shadow-sm text-sm leading-4 font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50"
          >
            <RefreshCw className="h-4 w-4 mr-1" />
            Refresh
          </button>
        </div>
        <div className="border-t border-gray-200">
          {vmsLoading ? (
            <div className="p-8 text-center">
              <Loader className="h-8 w-8 text-blue-500 animate-spin mx-auto" />
              <p className="mt-2 text-gray-500">Loading VMs...</p>
            </div>
          ) : (
            <table className="min-w-full divide-y divide-gray-200">
              <thead className="bg-gray-50">
                <tr>
                  <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Name</th>
                  <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Power</th>
                  <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">CPU/Memory</th>
                  <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">vVol Disks</th>
                  <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Actions</th>
                </tr>
              </thead>
              <tbody className="bg-white divide-y divide-gray-200">
                {vms?.map((vm) => (
                  <tr key={vm.moid}>
                    <td className="px-6 py-4 whitespace-nowrap text-sm font-medium text-gray-900">{vm.name}</td>
                    <td className="px-6 py-4 whitespace-nowrap text-sm text-gray-500">
                      <span className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium ${
                        vm.power_state === 'poweredOn' ? 'bg-green-100 text-green-800' : 'bg-gray-100 text-gray-800'
                      }`}>
                        {vm.power_state}
                      </span>
                    </td>
                    <td className="px-6 py-4 whitespace-nowrap text-sm text-gray-500">
                      {vm.cpu_count} vCPU / {(vm.memory_mb / 1024).toFixed(0)} GB
                    </td>
                    <td className="px-6 py-4 whitespace-nowrap text-sm text-gray-500">
                      {vm.disks.filter(d => d.is_vvol).length} disks
                    </td>
                    <td className="px-6 py-4 whitespace-nowrap text-sm">
                      <button
                        onClick={() => setSelectedVM(vm)}
                        className="inline-flex items-center px-3 py-1.5 border border-transparent text-xs font-medium rounded-md text-white bg-blue-600 hover:bg-blue-700"
                      >
                        <Play className="h-3 w-3 mr-1" />
                        Migrate
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>

      {/* Migrations Section */}
      <div className="bg-white shadow rounded-lg">
        <div className="px-4 py-5 sm:px-6 flex justify-between items-center">
          <div>
            <h3 className="text-lg leading-6 font-medium text-gray-900">Migration Jobs</h3>
            <p className="mt-1 text-sm text-gray-500">Recent and active migrations</p>
          </div>
          <button
            onClick={() => refetchMigrations()}
            className="inline-flex items-center px-3 py-2 border border-gray-300 shadow-sm text-sm leading-4 font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50"
          >
            <RefreshCw className="h-4 w-4 mr-1" />
            Refresh
          </button>
        </div>
        <div className="border-t border-gray-200">
          {migrationsLoading ? (
            <div className="p-8 text-center">
              <Loader className="h-8 w-8 text-blue-500 animate-spin mx-auto" />
            </div>
          ) : migrations?.length === 0 ? (
            <div className="p-8 text-center text-gray-500">No migrations yet</div>
          ) : (
            <table className="min-w-full divide-y divide-gray-200">
              <thead className="bg-gray-50">
                <tr>
                  <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase">Status</th>
                  <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase">VM Name</th>
                  <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase">Progress</th>
                  <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase">Current Step</th>
                  <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase">Proxmox</th>
                </tr>
              </thead>
              <tbody className="bg-white divide-y divide-gray-200">
                {migrations?.map((job: MigrationJob) => (
                  <tr key={job.id} className="hover:bg-gray-50 cursor-pointer">
                    <td className="px-6 py-4 whitespace-nowrap">
                      <Link to={`/migrations/${job.id}`} className="flex items-center">
                        {getStatusIcon(job.status)}
                        <span className="ml-2 text-sm text-gray-900 capitalize">{job.status}</span>
                      </Link>
                    </td>
                    <td className="px-6 py-4 whitespace-nowrap text-sm text-gray-900">
                      <Link to={`/migrations/${job.id}`}>{job.vm_name}</Link>
                    </td>
                    <td className="px-6 py-4 whitespace-nowrap">
                      <div className="w-full bg-gray-200 rounded-full h-2.5">
                        <div className="bg-blue-600 h-2.5 rounded-full" style={{ width: `${job.progress}%` }}></div>
                      </div>
                      <span className="text-xs text-gray-500">{job.progress}%</span>
                    </td>
                    <td className="px-6 py-4 text-sm text-gray-500 max-w-xs truncate">{job.current_step || '-'}</td>
                    <td className="px-6 py-4 whitespace-nowrap text-sm text-gray-500">
                      {job.proxmox_vmid ? `${job.proxmox_node}/${job.proxmox_vmid}` : '-'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>

      {selectedVM && (
        <MigrateModal vm={selectedVM} onClose={() => setSelectedVM(null)} onSuccess={() => {
          setSelectedVM(null)
          refetchMigrations()
        }} />
      )}
    </div>
  )
}

