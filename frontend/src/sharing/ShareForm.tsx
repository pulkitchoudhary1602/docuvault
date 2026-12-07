import { useId, useRef, useState, type FormEvent } from 'react'
import type { Permission, Share } from '../api/types'
import { validateEmail } from '../auth/validation'
import TextField from '../components/TextField'
import type { ListedDocument } from '../documents/queries'
import { isEmailError, shareErrorText } from './errors'
import PermissionSelect from './PermissionSelect'
import { useCreateShare } from './queries'

interface Props {
  document: ListedDocument
  /** Undefined until they are loaded. */
  shares: Share[] | undefined
}

export default function ShareForm({ document, shares }: Props) {
  const id = useId()
  const emailInput = useRef<HTMLInputElement>(null)
  const [email, setEmail] = useState('')
  const [permission, setPermission] = useState<Permission>('view')
  const [invalid, setInvalid] = useState<string>()
  const create = useCreateShare(document)

  function validate(address: string): string | undefined {
    const problem = validateEmail(address, 'Enter an email address.')
    if (problem) return problem
    // The server wouldn't complain. It would change the permission, maybe by accident.
    const isShared = shares?.some((share) => share.email.toLowerCase() === address.toLowerCase())
    return isShared ? 'Already shared with this person. Change their access below.' : undefined
  }

  function handleSubmit(event: FormEvent) {
    event.preventDefault()
    if (create.isPending || !shares) return
    const address = email.trim()
    const problem = validate(address)
    setInvalid(problem)
    create.reset()
    emailInput.current?.focus() // to fix it, or to add another person
    if (!problem) create.mutate({ email: address, permission }, { onSuccess: () => setEmail('') })
  }

  const serverError = create.error ? shareErrorText(create.error) : undefined
  const isAboutEmail = isEmailError(create.error)

  return (
    <form noValidate onSubmit={handleSubmit} className="space-y-3">
      <TextField
        ref={emailInput}
        label="Email"
        type="email"
        autoComplete="off"
        value={email}
        // Not disabled, because that would lose the focus.
        readOnly={create.isPending}
        error={invalid ?? (isAboutEmail ? serverError : undefined)}
        onChange={(event) => {
          setEmail(event.target.value)
          setInvalid(undefined)
          create.reset()
        }}
      />
      <div className="flex items-end justify-between gap-3">
        <div>
          <label htmlFor={`${id}-permission`} className="mb-1.5 block font-semibold">
            Permission
          </label>
          <PermissionSelect
            id={`${id}-permission`}
            className="py-2.5"
            value={permission}
            disabled={create.isPending}
            onChange={setPermission}
          />
        </div>
        <button type="submit" className="button-primary" disabled={create.isPending || !shares}>
          {create.isPending ? 'Sharing…' : 'Share'}
        </button>
      </div>
      {serverError && !isAboutEmail && (
        <p role="alert" className="text-danger">
          {serverError}
        </p>
      )}
    </form>
  )
}
