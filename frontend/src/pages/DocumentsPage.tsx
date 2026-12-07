import { useState } from 'react'
import Tabs from '../components/Tabs'
import DocumentList from '../documents/DocumentList'
import type { DocumentView } from '../documents/queries'
import UploadArea from '../documents/UploadArea'
import { useUploads } from '../documents/uploads'

const TABS: { id: DocumentView; label: string }[] = [
  { id: 'mine', label: 'My documents' },
  { id: 'shared', label: 'Shared with me' },
]

export default function DocumentsPage() {
  const [view, setView] = useState<DocumentView>('mine')
  const uploads = useUploads()

  return (
    <>
      <h1 className="mb-6 text-2xl font-bold">Documents</h1>
      <Tabs label="Documents" tabs={TABS} selected={view} onSelect={setView}>
        {view === 'mine' && (
          <UploadArea
            items={uploads.items}
            onAdd={uploads.add}
            onClearFinished={uploads.clearFinished}
          />
        )}
        <DocumentList key={view} view={view} />
      </Tabs>
    </>
  )
}
