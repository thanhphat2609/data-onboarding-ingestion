import { CircleXIcon, RotateCwIcon } from 'lucide-react'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'

/** Shown in place of what could not be loaded, so that an API that is down doesn't look like an empty list. */
export function LoadError({ what, error, onRetry }: { what: string; error: Error; onRetry: () => void }) {
  return (
    <Alert variant="destructive" className="mb-4">
      <CircleXIcon />
      <AlertTitle>Could not load {what}</AlertTitle>
      <AlertDescription className="grid justify-items-start gap-2">
        {error.message}
        <Button variant="outline" size="sm" onClick={onRetry}>
          <RotateCwIcon /> Try again
        </Button>
      </AlertDescription>
    </Alert>
  )
}
