import type { ReactNode } from 'react'
import { UploadsContext } from './uploads'
import { useUploadQueue } from './useUploadQueue'

/** Around all pages, so that uploads continue when going to another page. */
export default function UploadsProvider({ children }: { children: ReactNode }) {
  const uploads = useUploadQueue()
  return <UploadsContext value={uploads}>{children}</UploadsContext>
}
