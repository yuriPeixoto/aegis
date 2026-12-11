import React, { useRef, useState, memo } from 'react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { X, Send, AlertCircle, Loader2, Paperclip, XCircle } from 'lucide-react'
import { useCreateInternalTicket } from '../../hooks/useTickets'
import { useKeyboardShortcut } from '../../hooks/useKeyboardShortcut'
import { useSources } from '../../hooks/useSources'
import { useMe } from '../../hooks/useAuth'
import { FormSelect } from '../common/FormSelect'
import { MarkdownEditor } from '../common/MarkdownEditor'

interface InternalTicketModalProps {
  isOpen: boolean
  onClose: () => void
}

export const InternalTicketModal = memo(function InternalTicketModal({ isOpen, onClose }: InternalTicketModalProps) {
  const { t } = useTranslation()
  const { mutate, isPending, error } = useCreateInternalTicket()
  const { data: sources = [] } = useSources()
  const { data: me } = useMe()

  const [form, setForm] = useState({
    subject: '',
    description: '',
    type: 'improvement',
    priority: 'medium',
    source_id: null as number | null,
    assign_to_me: false,
  })
  const [files, setFiles] = useState<File[]>([])
  const [descriptionMode, setDescriptionMode] = useState<'write' | 'preview'>('write')
  const fileInputRef = useRef<HTMLInputElement>(null)

  useKeyboardShortcut('Escape', onClose, { enabled: isOpen, ignoreInputs: false })

  if (!isOpen) return null

  const handleFiles = (e: React.ChangeEvent<HTMLInputElement>) => {
    const picked = Array.from(e.target.files ?? [])
    setFiles((prev) => [...prev, ...picked])
    e.target.value = ''
  }

  const removeFile = (index: number) => {
    setFiles((prev) => prev.filter((_, i) => i !== index))
  }

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    if (!form.subject.trim() || !form.description.trim()) return

    mutate({
      ...form,
      files,
      meta: {
        url: window.location.href,
        userAgent: navigator.userAgent,
        version: '1.0.0',
      }
    }, {
      onSuccess: () => {
        onClose()
        setForm({ subject: '', description: '', type: 'improvement', priority: 'medium', source_id: null, assign_to_me: false })
        setFiles([])
        setDescriptionMode('write')
      }
    })
  }

  const TYPES = [
    { value: 'bug', label: t('inbox.internalTicket.typeBug') },
    { value: 'improvement', label: t('inbox.internalTicket.typeImprovement') },
    { value: 'suggestion', label: t('inbox.internalTicket.typeSuggestion') },
  ]

  const PRIORITIES = [
    { value: 'low', label: t('priority.LOW') },
    { value: 'medium', label: t('priority.MEDIUM') },
    { value: 'high', label: t('priority.HIGH') },
    { value: 'urgent', label: t('priority.URGENT') },
  ]

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-brand-dark/80 backdrop-blur-xs">
      <div className="bg-brand-dark border border-brand-border rounded-xl w-full max-w-lg shadow-2xl overflow-hidden animate-in fade-in zoom-in duration-200">
        <div className="px-6 py-4 border-b border-brand-border flex items-center justify-between">
          <h2 className="text-lg font-semibold text-slate-100 flex items-center gap-2">
            <Send className="w-5 h-5 text-brand-purple" />
            {t('inbox.internalTicket.title')}
          </h2>
          <button
            onClick={onClose}
            className="p-1.5 rounded-lg text-slate-500 hover:text-slate-200 hover:bg-white/5 transition-colors"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="p-6 space-y-4">
          {error && (
            <div className="p-3 rounded-lg bg-red-500/10 border border-red-500/20 text-red-400 text-sm flex items-center gap-2">
              <AlertCircle className="w-4 h-4 shrink-0" />
              {t('inbox.internalTicket.error')}
            </div>
          )}

          <div className="space-y-1.5">
            <label className="text-xs font-semibold text-slate-400 uppercase tracking-wider">
              {t('inbox.internalTicket.subject')}
            </label>
            <input
              required
              type="text"
              value={form.subject}
              onChange={(e) => setForm((prev) => ({ ...prev, subject: e.target.value }))}
              className="w-full bg-slate-800/50 border border-brand-border rounded-lg px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:outline-hidden focus:ring-2 focus:ring-brand-purple/40 focus:border-brand-purple/60 transition-all"
              placeholder={t('inbox.internalTicket.subjectPlaceholder')}
            />
          </div>

          <div className="grid grid-cols-2 gap-4">
            <FormSelect
              label={t('inbox.internalTicket.type')}
              value={form.type}
              options={TYPES}
              onChange={(v) => setForm((prev) => ({ ...prev, type: v }))}
            />
            <FormSelect
              label={t('inbox.internalTicket.priority')}
              value={form.priority}
              options={PRIORITIES}
              onChange={(v) => setForm((prev) => ({ ...prev, priority: v }))}
            />
          </div>

          {sources.filter((s) => s.slug !== 'aegis' && s.is_active).length > 0 && (() => {
            const clientOptions = [
              { value: '', label: t('inbox.internalTicket.clientPlaceholder') },
              ...sources
                .filter((s) => s.slug !== 'aegis' && s.is_active)
                .map((s) => ({ value: String(s.id), label: s.name })),
            ]
            return (
              <FormSelect
                label={`${t('inbox.internalTicket.client')} (${t('common.optional')})`}
                value={form.source_id != null ? String(form.source_id) : ''}
                options={clientOptions}
                onChange={(v) => setForm((prev) => ({ ...prev, source_id: v ? Number(v) : null }))}
              />
            )
          })()}

          {me && (
            <label className="flex items-center gap-2.5 cursor-pointer group">
              <input
                type="checkbox"
                checked={form.assign_to_me}
                onChange={(e) => setForm((prev) => ({ ...prev, assign_to_me: e.target.checked }))}
                className="w-4 h-4 rounded-sm border-brand-border bg-slate-800/50 text-brand-purple accent-brand-purple cursor-pointer"
              />
              <span className="text-sm text-slate-400 group-hover:text-slate-200 transition-colors">
                {t('inbox.internalTicket.assignToMe')}
                <span className="ml-1 text-slate-600 text-xs">({me.name})</span>
              </span>
            </label>
          )}

          <div className="space-y-1.5">
            <label className="text-xs font-semibold text-slate-400 uppercase tracking-wider">
              {t('inbox.internalTicket.description')}
            </label>
            <MarkdownEditor
              value={form.description}
              onChange={(e) => setForm((prev) => ({ ...prev, description: e.target.value }))}
              mode={descriptionMode}
              setMode={setDescriptionMode}
              placeholder={t('inbox.internalTicket.descriptionPlaceholder')}
              minHeightClassName="min-h-[110px]"
              surfaceClassName="bg-slate-800/50 border border-brand-border focus-within:ring-2 focus-within:ring-brand-purple/40 focus-within:border-brand-purple/60"
              writeLabel={t('inbox.markdownWrite')}
              previewLabel={t('inbox.markdownPreview')}
              emptyPreviewLabel={t('inbox.markdownEmptyPreview')}
            />
            <p className="text-[10px] text-slate-600">{t('inbox.internalTicket.descriptionMarkdownHint')}</p>
          </div>

          {/* Attachments */}
          <div className="space-y-2">
            <input
              ref={fileInputRef}
              type="file"
              multiple
              className="hidden"
              onChange={handleFiles}
            />
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              className="flex items-center gap-2 text-xs text-slate-400 hover:text-slate-200 transition-colors"
            >
              <Paperclip className="w-3.5 h-3.5" />
              {t('inbox.internalTicket.attachFiles')}
            </button>
            {files.length > 0 && (
              <ul className="space-y-1">
                {files.map((f, i) => (
                  <li key={i} className="flex items-center gap-2 text-xs text-slate-400 bg-slate-800/50 rounded-lg px-3 py-1.5">
                    <Paperclip className="w-3 h-3 shrink-0" />
                    <span className="truncate flex-1">{f.name}</span>
                    <span className="text-slate-600 shrink-0">
                      {f.size < 1024 * 1024
                        ? `${Math.round(f.size / 1024)}KB`
                        : `${(f.size / (1024 * 1024)).toFixed(1)}MB`}
                    </span>
                    <button type="button" onClick={() => removeFile(i)} className="hover:text-red-400 transition-colors">
                      <XCircle className="w-3.5 h-3.5" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="pt-2 flex justify-end gap-3">
            <button
              type="button"
              onClick={onClose}
              className="px-4 py-2 text-sm font-medium text-slate-400 hover:text-slate-100 transition-colors"
            >
              {t('inbox.cancel')}
            </button>
            <button
              disabled={isPending}
              type="submit"
              className="px-4 py-2 bg-brand-purple hover:bg-brand-purple/90 disabled:opacity-50 disabled:cursor-not-allowed text-white text-sm font-semibold rounded-lg shadow-lg shadow-brand-purple/20 transition-all flex items-center gap-2"
            >
              {isPending ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Send className="w-4 h-4" />
              )}
              {t('inbox.send')}
            </button>
          </div>
        </form>
      </div>
    </div>,
    document.body
  )
})
