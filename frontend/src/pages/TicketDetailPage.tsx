import { useRef, useState, useEffect, useCallback } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import {
  ArrowLeft, Clock, RefreshCw, ExternalLink, UserCircle, Send,
  ImageIcon, FileText, FileSpreadsheet, File, Download, Paperclip, X, Pencil, Lock, GitMerge, CalendarClock
} from 'lucide-react'
import type { TicketMessage } from '../types/ticket'
import {
  isNotFoundError,
  useTicket,
  useUpdateTicketStatus,
  useAssignTicket,
  useUpdatePriority,
  useUpdateType,
  useUsers,
  useMessages,
  useSendMessage,
  useOverrideSla,
} from '../hooks/useTickets'
import { useMe } from '../hooks/useAuth'
import { authorizedFetch } from '../lib/axios'
import { useKeyboardShortcut } from '../hooks/useKeyboardShortcut'
import { useCannedResponses, useApplyCannedResponse } from '../hooks/useCannedResponses'
import { toast } from 'sonner'
import { markTicketAsViewed } from '../hooks/useInboundNotifications'
import { useMarkTicketRead } from '../hooks/useNotifications'
import { StatusBadge } from '../components/inbox/StatusBadge'
import { tGfSubStatus } from '../lib/translations'
import { PriorityBadge } from '../components/inbox/PriorityBadge'
import { TypeBadge } from '../components/inbox/TypeBadge'
import { SlaBadge } from '../components/inbox/SlaBadge'
import { AttachmentsPanel } from '../components/inbox/AttachmentsPanel'
import { TicketUnavailable } from '../components/inbox/TicketUnavailable'
import { ChecklistPanel } from '../components/inbox/ChecklistPanel'
import { MergeTicketModal } from '../components/inbox/MergeTicketModal'
import TagSelector from '../components/inbox/TagSelector'
import { Markdown } from '../components/common/Markdown'
import { MarkdownEditor } from '../components/common/MarkdownEditor'
import { Avatar } from '../components/common/Avatar'

const ALLOWED_TRANSITIONS: Record<string, string[]> = {
  open:            ['in_progress', 'cancelled'],
  in_progress:     ['pending_closure', 'cancelled'],
  pending_closure: ['in_progress', 'closed'],
  resolved:        ['open', 'closed'],
  closed:          [],
  cancelled:       [],
}

const STATUS_ACTION_LABEL: Record<string, string> = {
  in_progress:     'status.action.startProgress',
  pending_closure: 'status.action.pendingClosure',
  resolved:        'status.action.resolve',
  cancelled:       'status.action.cancel',
  open:            'status.action.reopen',
  closed:          'status.action.close',
}

// When the same target status means different things depending on origin
function getActionLabel(currentStatus: string, nextStatus: string): string {
  if (nextStatus === 'in_progress' && currentStatus !== 'open') {
    return 'status.action.reopen'
  }
  return STATUS_ACTION_LABEL[nextStatus] ?? nextStatus
}

function formatDate(iso: string | null, locale: string) {
  if (!iso) return '—'
  return new Date(iso).toLocaleString(locale, {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function formatTime(iso: string, locale: string) {
  return new Date(iso).toLocaleString(locale, {
    day: '2-digit',
    month: '2-digit',
    year: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function FileIcon({ contentType }: { contentType: string }) {
  if (contentType.startsWith('image/')) return <ImageIcon className="w-3.5 h-3.5 text-sky-400 shrink-0" />
  if (contentType === 'application/pdf') return <FileText className="w-3.5 h-3.5 text-red-400 shrink-0" />
  if (contentType.includes('spreadsheet') || contentType.includes('excel') || contentType === 'text/csv')
    return <FileSpreadsheet className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
  return <File className="w-3.5 h-3.5 text-slate-400 shrink-0" />
}

function SecureImage({ url, alt, className }: { url: string; alt: string; className?: string }) {
  const [src, setSrc] = useState<string | null>(null)
  const [error, setError] = useState(false)

  useEffect(() => {
    let objectUrl: string | null = null
    authorizedFetch(url)
      .then((res) => {
        if (!res.ok) throw new Error('Failed')
        return res.blob()
      })
      .then((blob) => {
        objectUrl = URL.createObjectURL(blob)
        setSrc(objectUrl)
      })
      .catch(() => setError(true))

    return () => {
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [url])

  if (error) return <div className="text-[10px] text-red-500 italic uppercase tracking-wider">Failed to load image</div>
  if (!src) return <div className="w-32 h-32 bg-white/5 animate-pulse rounded-lg border border-white/10" />

  return <img src={src} alt={alt} className={className} />
}

async function triggerAttachmentDownload(att: { download_url: string; filename: string }) {
  const response = await authorizedFetch(att.download_url)
  if (!response.ok) throw new Error(`Download failed: ${response.status}`)
  const blob = await response.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = att.filename
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
}

function ImageLightboxModal({
  attachment,
  onClose,
}: {
  attachment: { download_url: string; filename: string }
  onClose: () => void
}) {
  useKeyboardShortcut('Escape', onClose, { enabled: true, ignoreInputs: false })

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/80 backdrop-blur-xs"
      onClick={onClose}
    >
      <div className="relative max-w-4xl max-h-full flex flex-col items-center gap-3" onClick={(e) => e.stopPropagation()}>
        <SecureImage
          url={attachment.download_url}
          alt={attachment.filename}
          className="max-h-[80vh] max-w-full object-contain rounded-lg"
        />
        <div className="flex items-center gap-2">
          <button
            onClick={() => triggerAttachmentDownload(attachment)}
            className="flex items-center gap-1.5 px-3 py-1.5 bg-white/10 hover:bg-white/20 text-white text-xs rounded-lg transition-colors"
          >
            <Download className="w-3.5 h-3.5" />
            {attachment.filename}
          </button>
          <button
            onClick={onClose}
            className="p-1.5 rounded-full bg-white/10 hover:bg-white/20 text-white transition-colors"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>
    </div>
  )
}

function MessageAttachments({ attachments }: { attachments: TicketMessage['attachments'] }) {
  const { t } = useTranslation()
  const [lightboxAtt, setLightboxAtt] = useState<{ download_url: string; filename: string } | null>(null)

  if (!attachments || attachments.length === 0) return null

  return (
    <div className="mt-3 space-y-2 w-full">
      {attachments.map((att) => {
        const isImage = att.content_type.startsWith('image/')
        return (
          <div key={att.id} className="group relative flex flex-col gap-1 max-w-sm" title={att.is_internal ? t('inbox.detail.internalAttachment') : undefined}>
            {isImage ? (
              <button
                onClick={() => setLightboxAtt(att)}
                className={`block rounded-lg overflow-hidden border transition-all active:scale-[0.98] text-left ${
                  att.is_internal
                    ? 'border-amber-700/40 hover:border-amber-600/70'
                    : 'border-white/10 hover:border-brand-accent/50'
                }`}
              >
                <SecureImage
                  url={att.download_url}
                  alt={att.filename}
                  className="max-h-64 w-auto object-contain bg-black/20"
                />
              </button>
            ) : (
              <button
                onClick={() => triggerAttachmentDownload(att)}
                className={`flex items-center gap-2 border rounded-lg px-3 py-2 transition-colors text-left w-full active:scale-[0.98] ${
                  att.is_internal
                    ? 'bg-amber-950/40 hover:bg-amber-950/60 border-amber-700/40'
                    : 'bg-white/5 hover:bg-white/10 border-white/10'
                }`}
              >
                <FileIcon contentType={att.content_type} />
                <div className="flex-1 min-w-0">
                  <p className="text-xs text-slate-300 truncate" title={att.filename}>
                    {att.filename}
                  </p>
                  <p className="text-[10px] text-slate-500">
                    {formatBytes(att.size_bytes)}
                  </p>
                </div>
                <Download className="w-3.5 h-3.5 text-slate-500 group-hover:text-slate-200 transition-colors" />
              </button>
            )}
          </div>
        )
      })}
      {lightboxAtt && <ImageLightboxModal attachment={lightboxAtt} onClose={() => setLightboxAtt(null)} />}
    </div>
  )
}

function EventItem({
  type,
  payload,
  date,
  locale,
}: {
  type: string
  payload: Record<string, unknown> | null
  date: string
  locale: string
}) {
  return (
    <div className="relative pl-4 pb-4">
      <div className="absolute left-0 top-1.5 bottom-0 w-px bg-brand-border" />
      <div className="absolute left-[-3px] top-1.5 w-1.5 h-1.5 rounded-full bg-brand-purple border border-brand-dark" />
      <div className="bg-white/5 border border-white/10 rounded-lg p-3 ml-2">
        <div className="flex items-center justify-between mb-1">
          <span className="text-xs font-mono text-brand-purple font-semibold uppercase tracking-wider">
            {type}
          </span>
          <span className="text-xs font-mono text-slate-400">{formatDate(date, locale)}</span>
        </div>
        {payload && Object.keys(payload).length > 0 && (
          <pre className="text-xs font-mono text-slate-400 overflow-x-auto whitespace-pre-wrap break-all">
            {JSON.stringify(payload, null, 2)}
          </pre>
        )}
      </div>
    </div>
  )
}

function DeploymentModal({
  onConfirm,
  onCancel,
}: {
  onConfirm: (deploymentAt: string | null, prNumber: string | null) => void
  onCancel: () => void
}) {
  const { t } = useTranslation()
  const [deploymentAt, setDeploymentAt] = useState('')
  const [prNumber, setPrNumber] = useState('')

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-xs">
      <div className="bg-brand-dark border border-brand-border rounded-xl shadow-2xl w-full max-w-sm mx-4">
        <div className="flex items-center justify-between px-5 py-4 border-b border-brand-border">
          <div className="flex items-center gap-2">
            <CalendarClock className="w-4 h-4 text-amber-400" />
            <h2 className="text-sm font-semibold text-slate-100">{t('inbox.detail.deployment.modalTitle')}</h2>
          </div>
          <button onClick={onCancel} className="text-slate-500 hover:text-slate-300 transition-colors">
            <X className="w-4 h-4" />
          </button>
        </div>
        <div className="px-5 py-4 space-y-4">
          <p className="text-xs text-slate-400">{t('inbox.detail.deployment.modalHint')}</p>
          <div>
            <label className="block text-xs text-slate-400 mb-1">{t('inbox.detail.deployment.scheduledAt')}</label>
            <input
              type="datetime-local"
              value={deploymentAt}
              onChange={(e) => setDeploymentAt(e.target.value)}
              className="w-full bg-brand-surface border border-brand-border rounded-md px-3 py-2 text-sm text-slate-200 focus:outline-hidden focus:border-amber-500"
            />
          </div>
          <div>
            <label className="block text-xs text-slate-400 mb-1">{t('inbox.detail.deployment.prNumber')}</label>
            <input
              type="text"
              value={prNumber}
              onChange={(e) => setPrNumber(e.target.value)}
              placeholder={t('inbox.detail.deployment.prPlaceholder')}
              className="w-full bg-brand-surface border border-brand-border rounded-md px-3 py-2 text-sm text-slate-200 placeholder-slate-600 focus:outline-hidden focus:border-amber-500"
            />
          </div>
        </div>
        <div className="flex justify-end gap-2 px-5 py-4 border-t border-brand-border">
          <button
            type="button"
            onClick={() => onConfirm(null, null)}
            className="px-3 py-1.5 text-xs text-slate-400 hover:text-slate-200 transition-colors"
          >
            {t('inbox.detail.deployment.skipInfo')}
          </button>
          <button
            type="button"
            onClick={() => onConfirm(deploymentAt || null, prNumber || null)}
            className="px-4 py-1.5 bg-amber-600 hover:bg-amber-500 text-white text-xs font-medium rounded-md transition-colors"
          >
            {t('inbox.detail.deployment.confirm')}
          </button>
        </div>
      </div>
    </div>
  )
}

export function TicketDetailPage() {
  const { id } = useParams<{ id: string }>()
  const ticketId = Number(id)
  const isValidTicketId = Number.isInteger(ticketId) && ticketId > 0
  const navigate = useNavigate()
  const { t, i18n } = useTranslation()
  const locale = i18n.language

  const { data: me } = useMe()
  const isAdmin = me?.role === 'admin'

  const {
    data: ticket,
    isLoading,
    error: ticketError,
    refetch: refetchTicket,
    isFetching: ticketFetching,
  } = useTicket(isValidTicketId ? ticketId : null)
  const ticketNotFound = !isValidTicketId || isNotFoundError(ticketError)
  const updateStatus = useUpdateTicketStatus(ticketId)
  const assignTicket = useAssignTicket(ticketId)
  const updatePriority = useUpdatePriority(ticketId)
  const updateType = useUpdateType(ticketId)
  const overrideSla = useOverrideSla(ticketId)
  const { data: users = [] } = useUsers()
  const { data: messages = [] } = useMessages(ticketId, { enabled: isValidTicketId && !ticketNotFound })
  const { mutate: sendMessage, isPending: sendPending } = useSendMessage(ticketId)
  const { data: canned = [] } = useCannedResponses()
  const applyCanned = useApplyCannedResponse()

  const [localAssignee, setLocalAssignee] = useState<number | ''>(ticket?.assigned_to?.id ?? '')

  useEffect(() => {
    setLocalAssignee(ticket?.assigned_to?.id ?? '')
  }, [ticket?.assigned_to?.id])

  const [replyBody, setReplyBody] = useState('')
  const [replyFile, setReplyFile] = useState<File | null>(null)
  const [isInternal, setIsInternal] = useState(false)
  const [replyMode, setReplyMode] = useState<'write' | 'preview'>('write')
  const [showMergeModal, setShowMergeModal] = useState(false)
  const [showDeploymentModal, setShowDeploymentModal] = useState(false)
  const [mentionQuery, setMentionQuery] = useState<string | null>(null)
  const [mentionAnchor, setMentionAnchor] = useState(0)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const bottomRef = useRef<HTMLDivElement>(null)

  const [showSlaForm, setShowSlaForm] = useState(false)
  const [slaOverrideDueAt, setSlaOverrideDueAt] = useState('')
  const [slaOverrideReason, setSlaOverrideReason] = useState('')
  const replyRef = useRef<HTMLTextAreaElement>(null)

  useKeyboardShortcut('r', () => {
    setReplyMode('write')
    setTimeout(() => replyRef.current?.focus(), 0)
  }, { enabled: !!ticket })

  const markTicketRead = useMarkTicketRead()

  // Mark ticket as viewed so the unread dot clears and notifications stop for this ticket
  useEffect(() => {
    if (!isValidTicketId) return
    markTicketAsViewed(ticketId)
    markTicketRead.mutate(ticketId)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- markTicketRead.mutate is stable (TanStack Query); including the mutation object itself would re-run this on every unrelated state change (isPending, etc.)
  }, [ticketId, isValidTicketId])

  // Tracks which ticket we've already auto-scrolled, so re-opening a ticket jumps
  // straight to the bottom (no animation) while a live new message still scrolls smoothly.
  const scrolledTicketRef = useRef<number | null>(null)

  useEffect(() => {
    if (isLoading || !ticket) return
    const isFirstScrollForTicket = scrolledTicketRef.current !== ticketId
    bottomRef.current?.scrollIntoView({ behavior: isFirstScrollForTicket ? 'auto' : 'smooth' })
    scrolledTicketRef.current = ticketId
  }, [isLoading, ticket, ticketId, messages.length])

  const extractMentions = useCallback((text: string): number[] => {
    return users.filter((u) => text.includes(`@${u.name}`)).map((u) => u.id)
  }, [users])

  const handleSend = useCallback((e: React.FormEvent) => {
    e.preventDefault()
    const trimmed = replyBody.trim()
    if (!trimmed) return
    sendMessage(
      {
        body: trimmed,
        file: replyFile,
        is_internal: isInternal,
        mentioned_user_ids: isInternal ? extractMentions(trimmed) : [],
      },
      { onSuccess: () => { setReplyBody(''); setReplyFile(null) } },
    )
  }, [replyBody, replyFile, isInternal, extractMentions, sendMessage])

  const handleReplyChange = useCallback((e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const value = e.target.value
    setReplyBody(value)
    if (!isInternal) { setMentionQuery(null); return }
    const cursor = e.target.selectionStart ?? value.length
    const match = value.slice(0, cursor).match(/@(\w*)$/)
    if (match) {
      setMentionQuery(match[1].toLowerCase())
      setMentionAnchor(cursor - match[0].length)
    } else {
      setMentionQuery(null)
    }
  }, [isInternal])

  const filteredMentionUsers = mentionQuery !== null
    ? users.filter((u) => u.name.toLowerCase().includes(mentionQuery!))
    : []

  const insertMention = useCallback((user: { id: number; name: string }) => {
    const cursor = replyRef.current?.selectionStart ?? replyBody.length
    const before = replyBody.slice(0, mentionAnchor)
    const after = replyBody.slice(cursor)
    setReplyBody(`${before}@${user.name} ${after}`)
    setMentionQuery(null)
    replyRef.current?.focus()
  }, [replyBody, mentionAnchor])

  function handleKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (mentionQuery !== null && filteredMentionUsers.length > 0) {
      if (e.key === 'Enter') { e.preventDefault(); insertMention(filteredMentionUsers[0]); return }
      if (e.key === 'Escape') { e.preventDefault(); setMentionQuery(null); return }
    }
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault()
      handleSend(e as unknown as React.FormEvent)
    }
  }

  if (!ticket && ticketNotFound) {
    return <TicketUnavailable reason="not-found" ticketRef={id ?? ''} />
  }

  if (!ticket && ticketError) {
    return (
      <TicketUnavailable reason="load-error" onRetry={() => void refetchTicket()} retrying={ticketFetching} />
    )
  }

  if (isLoading || !ticket) {
    return (
      <div className="flex items-center justify-center h-full">
        <span className="text-sm text-slate-500 font-mono animate-pulse">
          {t('inbox.detail.loading')}
        </span>
      </div>
    )
  }

  return (
    <>
    <div className="flex flex-col h-full">
      {/* Header */}
      <div className="shrink-0 flex items-center gap-3 px-6 py-3 border-b border-brand-border bg-brand-dark">
        <button
          onClick={() => navigate('/')}
          className="flex items-center gap-1.5 text-sm text-slate-400 hover:text-slate-100 transition-colors"
        >
          <ArrowLeft className="w-4 h-4" />
          {t('inbox.detail.back')}
        </button>
        <div className="w-px h-4 bg-brand-border" />
        <Avatar name={ticket.source_name} avatar={ticket.source_logo} mediaPath="/media/logos" size="xs" />
        <span className="text-xs font-mono text-slate-300 bg-white/5 border border-white/15 px-2 py-0.5 rounded-sm">
          {ticket.source_name}
        </span>
        <span className="text-xs font-mono text-slate-400 flex items-center gap-1">
          <ExternalLink className="w-3 h-3" />
          #{ticket.external_id}
        </span>
        <div className="flex items-center gap-1.5 ml-1 flex-wrap">
          {ticket.type && <TypeBadge type={ticket.type} />}
          {ticket.priority && <PriorityBadge priority={ticket.priority} />}
          <StatusBadge status={ticket.status} />
          {ticket.status.toUpperCase() === 'PENDING_CLOSURE' && (() => {
            const gfStatusRaw = (ticket.source_metadata as { gf_status_raw?: string } | null)?.gf_status_raw
            const hint = gfStatusRaw ? tGfSubStatus(locale, gfStatusRaw) : null
            return hint ? (
              <span className="text-[11px] font-mono text-slate-400" title="Status de origem no GF, antes do mapeamento para pending_closure (ADR-003)">
                ↳ {hint}
              </span>
            ) : null
          })()}
          <SlaBadge status={ticket.sla_status} dueAt={ticket.sla_due_at} />
          {ticket.occurrence_count > 1 && (
            <span
              className="text-[11px] font-mono text-amber-300 bg-amber-500/10 border border-amber-500/30 px-1.5 py-0.5 rounded-sm"
              title={ticket.last_occurrence_at ? new Date(ticket.last_occurrence_at).toLocaleString() : undefined}
            >
              {t('inbox.detail.occurrences', { count: ticket.occurrence_count })}
            </span>
          )}
          {ticket.previous_ticket_id && (
            <button
              onClick={() => navigate(`/tickets/${ticket.previous_ticket_id}`)}
              className="text-[11px] text-slate-400 hover:text-slate-200 underline transition-colors"
            >
              {t('inbox.detail.previousTicket', { id: ticket.previous_ticket_id })}
            </button>
          )}
        </div>
        <div className="ml-4 border-l border-white/10 pl-4 h-6 flex items-center">
          <TagSelector ticketId={ticket.id} currentTags={ticket.tags || []} />
        </div>
      </div>

      {/* Body */}
      <div className="flex-1 min-h-0 flex">
        {/* Left: conversation */}
        <div className="flex-1 flex flex-col min-h-0 border-r border-brand-border">
          <div className="px-6 py-3 border-b border-brand-border/50 shrink-0">
            <h1 className="text-base font-semibold text-white leading-snug">{ticket.subject}</h1>
          </div>

          {/* Merged banner */}
          {ticket.status === 'merged' && (
            <div className="shrink-0 px-6 py-3 bg-slate-800/60 border-b border-slate-700/50 flex items-center gap-2">
              <GitMerge className="w-3.5 h-3.5 text-slate-400 shrink-0" />
              <span className="text-xs text-slate-400">
                Este ticket foi mesclado em outro e está encerrado.
              </span>
            </div>
          )}

          {/* Messages thread — scrollable */}
          <div className="flex-1 min-h-0 overflow-y-auto px-6 py-5 space-y-4">
            {messages.length === 0 ? (
              <p className="text-xs text-slate-500 italic">{t('inbox.detail.noMessages')}</p>
            ) : (
              messages.map((msg) => {
                const isOutbound = msg.direction === 'outbound'
                if (msg.is_internal) {
                  return (
                    <div key={msg.id} className="flex flex-col gap-1">
                      <div className="max-w-[75%] rounded-xl px-4 py-2.5 text-sm leading-relaxed wrap-break-word bg-amber-950/40 border border-amber-700/40 text-amber-100">
                        <div className="flex items-center gap-1.5 mb-1.5">
                          <Lock className="w-3 h-3 text-amber-500 shrink-0" />
                          <span className="text-[10px] font-semibold text-amber-400 uppercase tracking-wider">
                            {t('inbox.detail.internalNote')}
                          </span>
                        </div>
                        <Markdown mentionClassName="font-semibold text-amber-300">{msg.body}</Markdown>
                        <MessageAttachments attachments={msg.attachments} />
                      </div>
                      <div className="flex items-center gap-1.5">
                        <span className="text-[10px] font-medium text-amber-600">{msg.author_name}</span>
                        <span className="text-[10px] text-slate-600">·</span>
                        <span className="text-[10px] font-mono text-slate-500">{formatTime(msg.created_at, locale)}</span>
                      </div>
                    </div>
                  )
                }
                return (
                  <div
                    key={msg.id}
                    className={`flex flex-col gap-1 ${isOutbound ? 'items-end' : 'items-start'}`}
                  >
                    <div
                      className={`max-w-[75%] rounded-xl px-4 py-2.5 text-sm leading-relaxed wrap-break-word ${
                        isOutbound
                          ? 'bg-brand-accent/20 border border-brand-accent/25 text-slate-100'
                          : 'bg-white/5 border border-white/10 text-slate-200'
                      }`}
                    >
                      <Markdown mentionClassName="font-semibold text-brand-accent">{msg.body}</Markdown>
                      <MessageAttachments attachments={msg.attachments} />
                    </div>
                    <div className={`flex items-center gap-1.5 ${isOutbound ? 'flex-row-reverse' : ''}`}>
                      <span className="text-[10px] font-medium text-slate-400">{msg.author_name}</span>
                      <span className="text-[10px] text-slate-600">·</span>
                      <span className="text-[10px] font-mono text-slate-500">
                        {formatTime(msg.created_at, locale)}
                      </span>
                    </div>
                  </div>
                )
              })
            )}
            <div ref={bottomRef} />
          </div>

          {/* Reply input — sticky at bottom */}
          <div className="shrink-0 px-6 py-4 border-t border-brand-border/50 bg-brand-dark space-y-3">
            <div className="flex items-center justify-between gap-4">
              <div className="flex items-center gap-2 overflow-x-auto no-scrollbar pb-1">
                {canned.map((res) => (
                  <button
                    key={res.id}
                    type="button"
                    disabled={applyCanned.isPending}
                    onClick={() => {
                      toast.promise(applyCanned.mutateAsync({ ticket_id: ticketId, canned_response_id: res.id }), {
                        loading: 'Aplicando resposta...',
                        success: 'Resposta aplicada com sucesso!',
                        error: 'Erro ao aplicar resposta.',
                      })
                    }}
                    className="shrink-0 px-2 py-1 bg-white/5 border border-white/10 rounded-md text-[10px] font-medium text-slate-400 hover:text-brand-purple hover:border-brand-purple/40 hover:bg-brand-purple/5 transition-all whitespace-nowrap disabled:opacity-50"
                  >
                    {res.title}
                  </button>
                ))}
                {canned.length === 0 && (
                  <span className="text-[10px] text-slate-600 italic">{t('settings.cannedResponses.empty')}</span>
                )}
              </div>
            </div>

            <form onSubmit={handleSend}>
              {/* Mode toggle */}
              <div className="flex gap-1 mb-2">
                <button
                  type="button"
                  onClick={() => setIsInternal(false)}
                  className={`text-[10px] font-semibold px-2.5 py-1 rounded transition-colors ${
                    !isInternal
                      ? 'bg-brand-accent/20 border border-brand-accent/40 text-brand-accent'
                      : 'text-slate-500 hover:text-slate-300'
                  }`}
                >
                  {t('inbox.detail.replyPublic')}
                </button>
                <button
                  type="button"
                  onClick={() => setIsInternal(true)}
                  className={`flex items-center gap-1 text-[10px] font-semibold px-2.5 py-1 rounded transition-colors ${
                    isInternal
                      ? 'bg-amber-950/60 border border-amber-700/50 text-amber-400'
                      : 'text-slate-500 hover:text-slate-300'
                  }`}
                >
                  <Lock className="w-2.5 h-2.5" />
                  {t('inbox.detail.internalNote')}
                </button>
              </div>

              <div className="flex gap-3 items-stretch">
              <div className="relative flex-1 flex flex-col">
                <MarkdownEditor
                  ref={replyRef}
                  value={replyBody}
                  onChange={handleReplyChange}
                  onKeyDown={handleKeyDown}
                  mode={replyMode}
                  setMode={setReplyMode}
                  onModeChange={(m) => { if (m === 'preview') setMentionQuery(null) }}
                  placeholder={isInternal ? t('inbox.detail.internalNotePlaceholder') : t('inbox.detail.replyPlaceholder')}
                  minHeightClassName="min-h-[140px]"
                  surfaceClassName={
                    isInternal
                      ? 'bg-amber-950/30 border border-amber-700/40 focus-within:border-amber-600'
                      : 'bg-slate-800 border border-slate-700 focus-within:border-brand-accent'
                  }
                  mentionClassName={isInternal ? 'font-semibold text-amber-300' : 'font-semibold text-brand-accent'}
                  writeLabel={t('inbox.markdownWrite')}
                  previewLabel={t('inbox.markdownPreview')}
                  emptyPreviewLabel={t('inbox.markdownEmptyPreview')}
                />
                {/* @mention dropdown */}
                {replyMode === 'write' && mentionQuery !== null && filteredMentionUsers.length > 0 && (
                  <div className="absolute bottom-full left-0 mb-1 w-48 bg-brand-surface border border-brand-border rounded-lg shadow-xl z-50 overflow-hidden">
                    {filteredMentionUsers.slice(0, 6).map((user) => (
                      <button
                        key={user.id}
                        type="button"
                        onMouseDown={(e) => { e.preventDefault(); insertMention(user) }}
                        className="w-full text-left px-3 py-2 text-xs text-slate-200 hover:bg-white/10 transition-colors"
                      >
                        <span className="text-amber-400 font-semibold">@</span>{user.name}
                      </button>
                    ))}
                  </div>
                )}
              </div>
              <div className="flex flex-col gap-2 shrink-0 justify-end">
                <input
                  ref={fileInputRef}
                  type="file"
                  className="hidden"
                  onChange={(e) => setReplyFile(e.target.files?.[0] ?? null)}
                />
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  className="p-2.5 rounded-lg bg-white/5 border border-white/10 text-slate-400 hover:text-slate-200 hover:bg-white/10 transition-colors"
                  title="Anexar arquivo"
                >
                  <Paperclip className="w-4 h-4" />
                </button>
                <button
                  type="submit"
                  disabled={sendPending || !replyBody.trim()}
                  className={`p-2.5 rounded-lg text-white disabled:opacity-40 transition-colors ${
                    isInternal ? 'bg-amber-700 hover:bg-amber-600' : 'bg-brand-accent hover:bg-brand-accent/90'
                  }`}
                  title={t('inbox.detail.send')}
                >
                  <Send className="w-4 h-4" />
                </button>
              </div>
            </div>
            {replyFile && (
              <div
                className={`flex items-center gap-2 mt-2 px-2 py-1.5 rounded-lg border text-xs text-slate-300 ${
                  isInternal ? 'bg-amber-950/40 border-amber-700/40' : 'bg-white/5 border-white/10'
                }`}
              >
                <Paperclip className={`w-3 h-3 shrink-0 ${isInternal ? 'text-amber-500' : 'text-brand-purple'}`} />
                <span className="truncate flex-1">{replyFile.name}</span>
                <button
                  type="button"
                  onClick={() => { setReplyFile(null); if (fileInputRef.current) fileInputRef.current.value = '' }}
                  className="text-slate-500 hover:text-slate-200 transition-colors shrink-0"
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            )}
            <p className="text-[10px] text-slate-600 mt-1.5">
              {isInternal ? t('inbox.detail.internalNoteHint') : t('inbox.detail.replyHint')}
            </p>
            </form>
          </div>
        </div>

        {/* Right: metadata + notes + history */}
        <div className="w-96 shrink-0 overflow-y-auto bg-brand-dark border-l border-brand-border">
          {/* Metadata */}
          <div className="px-5 py-5 border-b border-brand-border/50 space-y-4">
            {/* Status actions */}
            {(ALLOWED_TRANSITIONS[ticket.status] ?? []).length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {(ALLOWED_TRANSITIONS[ticket.status] ?? []).map((next) => (
                  <button
                    key={next}
                    disabled={updateStatus.isPending}
                    onClick={() => {
                      if (next === 'pending_closure') {
                        setShowDeploymentModal(true)
                      } else {
                        updateStatus.mutate({ status: next })
                      }
                    }}
                    className="text-xs font-semibold px-3 py-1 rounded-sm border border-white/15 bg-white/5 text-slate-200 hover:bg-white/10 hover:text-white transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {t(getActionLabel(ticket.status, next))}
                  </button>
                ))}
              </div>
            )}

            {/* Merge button — only for non-terminal tickets */}
            {ticket.status !== 'merged' && !['closed', 'cancelled'].includes(ticket.status) && (
              <button
                type="button"
                onClick={() => setShowMergeModal(true)}
                className="flex items-center gap-1.5 text-xs text-slate-500 hover:text-brand-purple transition-colors"
              >
                <GitMerge className="w-3.5 h-3.5" />
                Mesclar com outro ticket
              </button>
            )}

            {/* Agendar (#602) — leva pra Agenda com o ticket já "armado" pro próximo slot clicado */}
            <button
              type="button"
              onClick={() => navigate(`/agenda?ticketId=${ticket.id}`)}
              className="flex items-center gap-1.5 text-xs text-slate-500 hover:text-brand-accent transition-colors"
            >
              <CalendarClock className="w-3.5 h-3.5" />
              {t('inbox.detail.schedule')}
            </button>

            {/* Assignee */}
            <div className="flex items-center gap-2 text-xs text-slate-400">
              <UserCircle className="w-3.5 h-3.5 shrink-0" />
              <span className="shrink-0">{t('inbox.detail.assignedTo')}:</span>
              <select
                disabled={assignTicket.isPending}
                value={localAssignee}
                onChange={(e) => {
                  const userId = e.target.value === '' ? null : Number(e.target.value)
                  setLocalAssignee(userId ?? '')
                  assignTicket.mutate({ user_id: userId })
                }}
                className="flex-1 bg-brand-surface border border-white/15 rounded-sm px-2 py-0.5 text-xs text-slate-200 cursor-pointer focus:outline-hidden focus:border-brand-purple disabled:opacity-50"
              >
                <option value="">{t('inbox.detail.unassigned')}</option>
                {users.map((u) => (
                  <option key={u.id} value={u.id}>
                    {u.name}
                  </option>
                ))}
              </select>
            </div>

            {/* Opener */}
            {!!ticket.source_metadata?.user_name && (
              <div className="flex items-center gap-2 text-xs text-slate-400">
                <UserCircle className="w-3.5 h-3.5 shrink-0" />
                <span>
                  {t('inbox.detail.openedBy')}:{' '}
                  <span className="text-slate-200 font-medium">
                    {String(ticket.source_metadata.user_name)}
                  </span>
                </span>
              </div>
            )}

            {/* Priority */}
            <div className="flex items-center gap-2 text-xs text-slate-400">
              <span className="shrink-0">Prioridade:</span>
              <select
                disabled={updatePriority.isPending}
                value={ticket.priority ?? ''}
                onChange={(e) => updatePriority.mutate({ priority: e.target.value })}
                className="flex-1 bg-brand-surface border border-white/15 rounded-sm px-2 py-0.5 text-xs text-slate-200 cursor-pointer focus:outline-hidden focus:border-brand-purple disabled:opacity-50"
              >
                <option value="low">Baixa</option>
                <option value="medium">Média</option>
                <option value="high">Alta</option>
                <option value="urgent">Urgente</option>
              </select>
            </div>

            {/* Type — admin-only: type drives the GF quality-review workflow (ADR-003),
                changing it is a deliberate call, not routine agent triage like priority. */}
            {isAdmin && (
              <div className="flex items-center gap-2 text-xs text-slate-400">
                <span className="shrink-0">Tipo:</span>
                <select
                  disabled={updateType.isPending}
                  value={ticket.type ?? ''}
                  onChange={(e) => updateType.mutate({ type: e.target.value })}
                  className="flex-1 bg-brand-surface border border-white/15 rounded-sm px-2 py-0.5 text-xs text-slate-200 cursor-pointer focus:outline-hidden focus:border-brand-purple disabled:opacity-50"
                >
                  <option value="bug">Bug</option>
                  <option value="improvement">Melhoria</option>
                  <option value="question">Dúvida</option>
                  <option value="support">Suporte</option>
                </select>
              </div>
            )}

            {/* Dates */}
            <div className="space-y-2">
              <div className="flex items-center gap-2 text-xs text-slate-400">
                <Clock className="w-3.5 h-3.5 shrink-0" />
                <span>
                  {t('inbox.detail.createdAt')}:{' '}
                  <span className="text-slate-300 font-mono">
                    {formatDate(ticket.source_created_at, locale)}
                  </span>
                </span>
              </div>
              <div className="flex items-center gap-2 text-xs text-slate-400">
                <RefreshCw className="w-3.5 h-3.5 shrink-0" />
                <span>
                  {t('inbox.detail.updatedAt')}:{' '}
                  <span className="text-slate-300 font-mono">
                    {formatDate(ticket.source_updated_at, locale)}
                  </span>
                </span>
              </div>

              {/* SLA deadline + admin override */}
              {ticket.sla_due_at && (
                <div className="flex items-center gap-2 text-xs text-slate-400">
                  <Clock className="w-3.5 h-3.5 shrink-0 text-brand-purple" />
                  <span className="flex-1">
                    SLA:{' '}
                    <span className="text-slate-300 font-mono">
                      {formatDate(ticket.sla_due_at, locale)}
                    </span>
                  </span>
                  {isAdmin && (
                    <button
                      onClick={() => {
                        const local = new Date(ticket.sla_due_at!)
                        const offset = local.getTimezoneOffset() * 60000
                        setSlaOverrideDueAt(
                          new Date(local.getTime() - offset).toISOString().slice(0, 16)
                        )
                        setSlaOverrideReason('')
                        setShowSlaForm((v) => !v)
                      }}
                      className="text-slate-500 hover:text-brand-purple transition-colors shrink-0"
                      title="Alterar prazo SLA"
                    >
                      <Pencil className="w-3 h-3" />
                    </button>
                  )}
                </div>
              )}

              {/* Inline SLA override form */}
              {showSlaForm && isAdmin && (
                <div className="mt-1 p-3 bg-white/5 border border-white/10 rounded-lg space-y-2">
                  <p className="text-[10px] font-semibold text-slate-400 uppercase tracking-wider">
                    Alterar prazo SLA
                  </p>
                  <input
                    type="datetime-local"
                    value={slaOverrideDueAt}
                    onChange={(e) => setSlaOverrideDueAt(e.target.value)}
                    className="w-full bg-brand-surface border border-white/15 rounded-sm px-2 py-1 text-xs text-slate-200 focus:outline-hidden focus:border-brand-purple"
                  />
                  <input
                    type="text"
                    value={slaOverrideReason}
                    onChange={(e) => setSlaOverrideReason(e.target.value)}
                    placeholder="Motivo (opcional)"
                    className="w-full bg-brand-surface border border-white/15 rounded-sm px-2 py-1 text-xs text-slate-200 placeholder:text-slate-600 focus:outline-hidden focus:border-brand-purple"
                  />
                  <div className="flex gap-2 pt-1">
                    <button
                      disabled={!slaOverrideDueAt || overrideSla.isPending}
                      onClick={() => {
                        overrideSla.mutate(
                          {
                            due_at: new Date(slaOverrideDueAt).toISOString(),
                            reason: slaOverrideReason || undefined,
                          },
                          { onSuccess: () => setShowSlaForm(false) },
                        )
                      }}
                      className="flex-1 text-xs font-semibold py-1 rounded-sm bg-brand-purple text-white hover:bg-brand-purple/80 disabled:opacity-40 transition-colors"
                    >
                      Salvar
                    </button>
                    <button
                      onClick={() => setShowSlaForm(false)}
                      className="flex-1 text-xs py-1 rounded-sm border border-white/15 text-slate-400 hover:text-slate-200 transition-colors"
                    >
                      Cancelar
                    </button>
                  </div>
                </div>
              )}
            </div>

            {/* Description */}
            {ticket.description && (
              <div>
                <p className="text-[10px] font-semibold text-slate-500 uppercase tracking-widest mb-2">
                  {t('inbox.detail.description')}
                </p>
                <div className="text-sm text-slate-300 leading-relaxed bg-white/5 border border-white/10 rounded-lg p-3">
                  <Markdown>{ticket.description}</Markdown>
                </div>
              </div>
            )}
          </div>

          {/* Checklist */}
          <ChecklistPanel ticketId={ticket.id} items={ticket.checklist_items} />

          {/* Attachments */}
          <div className="border-b border-brand-border/50">
            <AttachmentsPanel ticketId={ticket.id} />
          </div>

          {/* Event history */}
          <div className="px-5 py-4">
            <h3 className="text-xs font-semibold text-slate-400 uppercase tracking-widest mb-4">
              {t('inbox.detail.eventHistory')}
            </h3>
            {ticket.events.length === 0 ? (
              <p className="text-sm text-slate-500 font-mono">{t('inbox.detail.noEvents')}</p>
            ) : (
              <div>
                {ticket.events.map((ev) => (
                  <EventItem
                    key={ev.id}
                    type={ev.event_type}
                    payload={ev.payload}
                    date={ev.occurred_at}
                    locale={locale}
                  />
                ))}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>

    {showDeploymentModal && (
      <DeploymentModal
        onConfirm={(deploymentAt, prNumber) => {
          setShowDeploymentModal(false)
          updateStatus.mutate({
            status: 'pending_closure',
            deployment_scheduled_at: deploymentAt,
            pr_number: prNumber,
          })
        }}
        onCancel={() => setShowDeploymentModal(false)}
      />
    )}

    {showMergeModal && ticket && (
      <MergeTicketModal
        sourceTicket={ticket}
        onClose={() => setShowMergeModal(false)}
        onMerged={(targetId) => {
          setShowMergeModal(false)
          navigate(`/tickets/${targetId}`)
        }}
      />
    )}
    </>
  )
}
