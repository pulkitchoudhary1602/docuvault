import { createContext, useContext } from 'react'
import type { useUploadQueue } from './useUploadQueue'

type Uploads = ReturnType<typeof useUploadQueue>

export const UploadsContext = createContext<Uploads | null>(null)

export function useUploads(): Uploads {
  const uploads = useContext(UploadsContext)
  if (!uploads) throw new Error('useUploads must be used inside UploadsProvider')
  return uploads
}
