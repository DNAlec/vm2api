// Rust owns admission. These leases only protect host kernels from lifecycle
// recycling while an admitted request is preparing or using their transport.
const active = new Map()
const owners = new WeakMap()

export function acquireCodexKernelUse(vmId) {
  const key = String(vmId || '')
  const lease = {
    release() {
      if (!owners.has(lease)) return
      owners.delete(lease)
      const count = (active.get(key) || 1) - 1
      if (count) active.set(key, count)
      else active.delete(key)
    },
  }
  owners.set(lease, key)
  active.set(key, (active.get(key) || 0) + 1)
  return lease
}

export function codexKernelUsers(vmId) {
  return active.get(String(vmId || '')) || 0
}

export function ownsCodexKernelUse(vmId, lease) {
  return lease != null && owners.get(lease) === String(vmId || '')
}
