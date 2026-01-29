import { useState } from 'react'
import { useParams, Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, CheckCircle, XCircle, Clock, Loader, AlertTriangle, RotateCcw, Trash2, PauseCircle, CheckCircle2, XOctagon } from 'lucide-react'
import { getMigration, getMigrationLogs, cancelMigration, restartMigration, cleanupMigration, approveMigration, rejectMigration, JobLog, DiskMapping } from '../api'

export default function MigrationDetail() {
  const { id } = useParams<{ id: string }>()
  const jobId = parseInt(id || '0')
  const [showCleanupModal, setShowCleanupModal] = useState(false)
  const [cleanupDeleteVolumes, setCleanupDeleteVolumes] = useState(false)
  const [cleanupRestartSource, setCleanupRestartSource] = useState(false)
  const [cleanupInProgress, setCleanupInProgress] = useState(false)
  const [approvalInProgress, setApprovalInProgress] = useState(false)

  const { data: job, refetch: refetchJob } = useQuery({
    queryKey: ['migration', jobId],
    queryFn: () => getMigration(jobId),
    refetchInterval: (query) => query.state.data?.status === 'running' ? 2000 : false,
  })

  const { data: logs, refetch: refetchLogs } = useQuery({
    queryKey: ['migrationLogs', jobId],
    queryFn: () => getMigrationLogs(jobId),
    refetchInterval: job?.status === 'running' ? 2000 : false,
  })

  const handleCancel = async () => {
    if (confirm('Are you sure you want to cancel this migration?')) {
      await cancelMigration(jobId)
      refetchJob()
    }
  }

  const handleRestart = async () => {
    if (confirm('Restart this migration from where it failed?')) {
      await restartMigration(jobId)
      refetchJob()
    }
  }

  const handleCleanup = async () => {
    setCleanupInProgress(true)
    try {
      await cleanupMigration(jobId, {
        delete_volumes: cleanupDeleteVolumes,
        restart_source_vm: cleanupRestartSource,
      })
      setShowCleanupModal(false)
      refetchJob()
      refetchLogs()
    } catch (error) {
      console.error('Cleanup failed:', error)
      alert('Cleanup failed. Check the logs for details.')
      refetchLogs()  // Refetch logs even on error to show what happened
    } finally {
      setCleanupInProgress(false)
    }
  }

  const handleApprove = async () => {
    setApprovalInProgress(true)
    try {
      await approveMigration(jobId)
      refetchJob()
    } catch (error) {
      console.error('Approval failed:', error)
      alert('Approval failed. Check the logs for details.')
    } finally {
      setApprovalInProgress(false)
    }
  }

  const handleReject = async () => {
    if (confirm('Are you sure you want to reject this migration? It will be cancelled.')) {
      setApprovalInProgress(true)
      try {
        await rejectMigration(jobId)
        refetchJob()
      } catch (error) {
        console.error('Rejection failed:', error)
        alert('Rejection failed. Check the logs for details.')
      } finally {
        setApprovalInProgress(false)
      }
    }
  }

  const getStatusIcon = (status: string) => {
    switch (status) {
      case 'completed':
        return <CheckCircle className="h-8 w-8 text-green-500" />
      case 'failed':
        return <XCircle className="h-8 w-8 text-red-500" />
      case 'running':
        return <Loader className="h-8 w-8 text-blue-500 animate-spin" />
      case 'cancelled':
        return <AlertTriangle className="h-8 w-8 text-yellow-500" />
      case 'pending_approval':
        return <PauseCircle className="h-8 w-8 text-orange-500" />
      default:
        return <Clock className="h-8 w-8 text-gray-500" />
    }
  }

  const getLogLevelColor = (level: string) => {
    switch (level.toLowerCase()) {
      case 'error':
        return 'text-red-600 bg-red-50'
      case 'warning':
        return 'text-yellow-600 bg-yellow-50'
      case 'info':
        return 'text-blue-600 bg-blue-50'
      default:
        return 'text-gray-600 bg-gray-50'
    }
  }

  if (!job) {
    return (
      <div className="flex items-center justify-center h-64">
        <Loader className="h-8 w-8 text-blue-500 animate-spin" />
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <Link to="/" className="inline-flex items-center text-sm text-gray-500 hover:text-gray-700">
          <ArrowLeft className="h-4 w-4 mr-1" />
          Back to Dashboard
        </Link>
        <div className="flex space-x-2">
          {job.status === 'running' && !job.current_step?.includes('Cleanup pending') && (
            <button
              onClick={handleCancel}
              className="inline-flex items-center px-3 py-2 border border-red-300 text-sm font-medium rounded-md text-red-700 bg-white hover:bg-red-50"
            >
              Cancel Migration
            </button>
          )}
          {(job.status === 'failed' || job.status === 'cancelled' || job.current_step?.includes('Cleanup pending')) && (
            <>
              <button
                onClick={handleRestart}
                className="inline-flex items-center px-3 py-2 border border-blue-300 text-sm font-medium rounded-md text-blue-700 bg-white hover:bg-blue-50"
              >
                <RotateCcw className="h-4 w-4 mr-1" />
                Restart Migration
              </button>
              <button
                onClick={() => setShowCleanupModal(true)}
                className="inline-flex items-center px-3 py-2 border border-orange-300 text-sm font-medium rounded-md text-orange-700 bg-white hover:bg-orange-50"
              >
                <Trash2 className="h-4 w-4 mr-1" />
                Cleanup
              </button>
            </>
          )}
        </div>
      </div>

      {/* Cleanup Modal */}
      {showCleanupModal && (
        <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center z-50">
          <div className="bg-white rounded-lg p-6 max-w-md w-full mx-4">
            <h3 className="text-lg font-semibold text-gray-900 mb-4">Cleanup Failed Migration</h3>
            <p className="text-sm text-gray-600 mb-4">
              This will remove the Proxmox VM (if created), detach LUNs from the host group,
              and clean up multipath devices on all cluster nodes.
            </p>

            <div className="space-y-3 mb-6">
              <label className="flex items-center">
                <input
                  type="checkbox"
                  checked={cleanupDeleteVolumes}
                  onChange={(e) => setCleanupDeleteVolumes(e.target.checked)}
                  className="h-4 w-4 text-blue-600 focus:ring-blue-500 border-gray-300 rounded"
                />
                <span className="ml-2 text-sm text-gray-700">
                  Delete cloned volumes from Pure Storage
                </span>
              </label>

              <label className="flex items-center">
                <input
                  type="checkbox"
                  checked={cleanupRestartSource}
                  onChange={(e) => setCleanupRestartSource(e.target.checked)}
                  className="h-4 w-4 text-blue-600 focus:ring-blue-500 border-gray-300 rounded"
                />
                <span className="ml-2 text-sm text-gray-700">
                  Restart source VMware VM
                </span>
              </label>
            </div>

            <div className="flex justify-end space-x-3">
              <button
                onClick={() => setShowCleanupModal(false)}
                disabled={cleanupInProgress}
                className="px-4 py-2 text-sm font-medium text-gray-700 bg-gray-100 hover:bg-gray-200 rounded-md disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                onClick={handleCleanup}
                disabled={cleanupInProgress}
                className="px-4 py-2 text-sm font-medium text-white bg-orange-600 hover:bg-orange-700 rounded-md disabled:opacity-50 flex items-center"
              >
                {cleanupInProgress ? (
                  <>
                    <Loader className="h-4 w-4 mr-1 animate-spin" />
                    Cleaning up...
                  </>
                ) : (
                  'Run Cleanup'
                )}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Approval Required Card */}
      {job.status === 'pending_approval' && job.pending_approval_data && (
        <div className="bg-orange-50 border-2 border-orange-300 rounded-lg p-6 shadow-lg">
          <div className="flex items-start space-x-4">
            <AlertTriangle className="h-8 w-8 text-orange-500 flex-shrink-0" />
            <div className="flex-1">
              <h3 className="text-lg font-semibold text-orange-900 mb-2">Approval Required</h3>
              <p className="text-sm text-orange-700 mb-4">{job.pending_approval_data.message}</p>

              {/* Disk Mapping Table */}
              <div className="bg-white rounded-md border border-orange-200 overflow-hidden mb-4">
                <table className="min-w-full divide-y divide-gray-200">
                  <thead className="bg-gray-50">
                    <tr>
                      <th className="px-4 py-2 text-left text-xs font-medium text-gray-500 uppercase">Disk</th>
                      <th className="px-4 py-2 text-left text-xs font-medium text-gray-500 uppercase">Size</th>
                      <th className="px-4 py-2 text-left text-xs font-medium text-gray-500 uppercase">Source Volume</th>
                      <th className="px-4 py-2 text-left text-xs font-medium text-gray-500 uppercase">Match Method</th>
                    </tr>
                  </thead>
                  <tbody className="bg-white divide-y divide-gray-200">
                    {job.pending_approval_data.disk_mappings.map((disk: DiskMapping) => (
                      <tr key={disk.disk_index} className={disk.match_method === 'size' ? 'bg-yellow-50' : disk.match_method === 'not_found' ? 'bg-red-50' : ''}>
                        <td className="px-4 py-2 text-sm font-medium text-gray-900">{disk.disk_label}</td>
                        <td className="px-4 py-2 text-sm text-gray-500">{disk.disk_size.toFixed(1)} GB</td>
                        <td className="px-4 py-2 text-sm text-gray-500 font-mono truncate max-w-xs" title={disk.source_volume || 'Not found'}>
                          {disk.source_volume ? disk.source_volume.split('/').pop() : <span className="text-red-500">Not found</span>}
                        </td>
                        <td className="px-4 py-2 text-sm">
                          {disk.match_method === 'vvol_id' && (
                            <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-green-100 text-green-800">
                              <CheckCircle2 className="h-3 w-3 mr-1" /> vVol ID
                            </span>
                          )}
                          {disk.match_method === 'size' && (
                            <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-yellow-100 text-yellow-800">
                              <AlertTriangle className="h-3 w-3 mr-1" /> Size Match
                            </span>
                          )}
                          {disk.match_method === 'not_found' && (
                            <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-red-100 text-red-800">
                              <XOctagon className="h-3 w-3 mr-1" /> Not Found
                            </span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <div className="text-sm text-orange-700 mb-4">
                <strong>Warning:</strong> {job.pending_approval_data.size_matched_count} disk(s) matched by size only.
                This may be inaccurate if multiple disks have the same size.
              </div>

              {/* Approve/Reject Buttons */}
              <div className="flex space-x-3">
                <button
                  onClick={handleApprove}
                  disabled={approvalInProgress}
                  className="inline-flex items-center px-4 py-2 border border-transparent text-sm font-medium rounded-md shadow-sm text-white bg-green-600 hover:bg-green-700 focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-green-500 disabled:opacity-50"
                >
                  {approvalInProgress ? (
                    <>
                      <Loader className="h-4 w-4 mr-1 animate-spin" />
                      Processing...
                    </>
                  ) : (
                    <>
                      <CheckCircle2 className="h-4 w-4 mr-1" />
                      Approve & Continue
                    </>
                  )}
                </button>
                <button
                  onClick={handleReject}
                  disabled={approvalInProgress}
                  className="inline-flex items-center px-4 py-2 border border-red-300 text-sm font-medium rounded-md text-red-700 bg-white hover:bg-red-50 focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-red-500 disabled:opacity-50"
                >
                  <XOctagon className="h-4 w-4 mr-1" />
                  Reject & Cancel
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Job Status Card */}
      <div className="bg-white shadow rounded-lg p-6">
        <div className="flex items-start space-x-4">
          {getStatusIcon(job.status)}
          <div className="flex-1">
            <h2 className="text-xl font-semibold text-gray-900">{job.vm_name}</h2>
            <p className="text-sm text-gray-500 capitalize">{job.status}</p>
          </div>
        </div>

        <div className="mt-6">
          <div className="flex justify-between text-sm text-gray-600 mb-1">
            <span>{job.current_step || 'Waiting...'}</span>
            <span>{job.progress}%</span>
          </div>
          <div className="w-full bg-gray-200 rounded-full h-3">
            <div
              className={`h-3 rounded-full transition-all duration-500 ${
                job.status === 'failed' ? 'bg-red-500' :
                job.status === 'completed' ? 'bg-green-500' : 'bg-blue-600'
              }`}
              style={{ width: `${job.progress}%` }}
            ></div>
          </div>
        </div>

        {job.error_message && (
          <div className="mt-4 p-4 bg-red-50 rounded-md">
            <p className="text-sm text-red-700">{job.error_message}</p>
          </div>
        )}

        <div className="mt-6 grid grid-cols-2 md:grid-cols-4 gap-4 text-sm">
          <div>
            <span className="text-gray-500">VMware VM ID:</span>
            <p className="font-mono text-gray-900">{job.vmware_vm_id}</p>
          </div>
          <div>
            <span className="text-gray-500">Proxmox Node:</span>
            <p className="text-gray-900">{job.proxmox_node || '-'}</p>
          </div>
          <div>
            <span className="text-gray-500">Proxmox VMID:</span>
            <p className="text-gray-900">{job.proxmox_vmid || '-'}</p>
          </div>
          <div>
            <span className="text-gray-500">Started:</span>
            <p className="text-gray-900">{new Date(job.created_at).toLocaleString()}</p>
          </div>
        </div>
      </div>

      {/* Logs */}
      <div className="bg-white shadow rounded-lg">
        <div className="px-6 py-4 border-b">
          <h3 className="text-lg font-medium text-gray-900">Migration Logs</h3>
        </div>
        <div className="p-4 max-h-96 overflow-y-auto font-mono text-sm">
          {logs?.length === 0 ? (
            <p className="text-gray-500 text-center py-4">No logs yet</p>
          ) : (
            <div className="space-y-1">
              {logs?.map((log: JobLog) => (
                <div key={log.id} className={`px-2 py-1 rounded ${getLogLevelColor(log.level)}`}>
                  <span className="text-gray-400">{new Date(log.timestamp).toLocaleTimeString()}</span>
                  {' '}
                  <span className="font-semibold uppercase">[{log.level}]</span>
                  {' '}
                  {log.message}
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

