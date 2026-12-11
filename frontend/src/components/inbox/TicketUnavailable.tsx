import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router-dom'
import { FileQuestion, TriangleAlert } from 'lucide-react'

type TicketUnavailableProps =
  | { reason: 'not-found'; ticketRef: string }
  | { reason: 'load-error'; onRetry: () => void; retrying: boolean }

/** Shown in place of the ticket detail when it does not exist or could not be loaded. */
export function TicketUnavailable(props: TicketUnavailableProps) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const isNotFound = props.reason === 'not-found'

  return (
    <div className="flex items-center justify-center h-full p-6">
      <div role="alert" className="text-center max-w-sm">
        <div
          className={`w-14 h-14 rounded-2xl inline-flex items-center justify-center mb-4 border ${
            isNotFound
              ? 'bg-slate-400/10 border-slate-400/25 text-slate-400'
              : 'bg-red-500/10 border-red-500/30 text-red-400'
          }`}
        >
          {isNotFound ? <FileQuestion className="w-7 h-7" /> : <TriangleAlert className="w-7 h-7" />}
        </div>
        <h2 className="text-base font-semibold text-slate-100 mb-1.5">
          {isNotFound
            ? t('inbox.detail.notFound.title', { ref: props.ticketRef })
            : t('inbox.detail.loadError.title')}
        </h2>
        <p className="text-sm text-slate-400 mb-5">
          {isNotFound ? t('inbox.detail.notFound.body') : t('inbox.detail.loadError.body')}
        </p>
        <div className="flex gap-2 justify-center">
          {props.reason === 'load-error' && (
            <button type="button" className="btn-primary" onClick={props.onRetry} disabled={props.retrying}>
              {props.retrying ? t('inbox.detail.loading') : t('inbox.detail.loadError.retry')}
            </button>
          )}
          <button
            type="button"
            className={
              isNotFound
                ? 'btn-primary'
                : 'px-4 py-2.5 rounded-lg text-sm font-semibold text-slate-300 bg-brand-surface border border-brand-border hover:text-slate-100 transition-colors'
            }
            onClick={() => navigate('/')}
          >
            {t('inbox.detail.goToInbox')}
          </button>
        </div>
      </div>
    </div>
  )
}
