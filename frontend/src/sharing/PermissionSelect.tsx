import type { ComponentProps } from 'react'
import type { Permission } from '../api/types'

interface Props extends Omit<ComponentProps<'select'>, 'value' | 'onChange'> {
  value: Permission
  onChange: (permission: Permission) => void
}

export default function PermissionSelect({ onChange, className = '', ...props }: Props) {
  return (
    <select
      {...props}
      className={`rounded border border-edge bg-white px-2 ${className}`}
      onChange={(event) => onChange(event.target.value as Permission)}
    >
      <option value="view">View</option>
      <option value="edit">Edit</option>
    </select>
  )
}
