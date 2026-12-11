import { useTranslation } from 'react-i18next'
import type { SearchMatch, SnippetSegment } from '../../types/ticket'

export function HighlightedText({ segments }: { segments: SnippetSegment[] }) {
  return (
    <>
      {segments.map((segment, index) =>
        segment.match ? (
          <mark key={index} className="bg-yellow-400/20 text-yellow-200 rounded-xs px-0.5">
            {segment.text}
          </mark>
        ) : (
          <span key={index}>{segment.text}</span>
        ),
      )}
    </>
  )
}

// Shown under the subject when the search term is not in it: where it was found
// (description, message or internal note) and the excerpt around it.
export function SearchMatchLine({ match }: { match: SearchMatch }) {
  const { t } = useTranslation()
  if (match.field === 'subject' || match.field === 'reference' || match.snippet.length === 0) {
    return null
  }

  return (
    <div className="flex items-baseline gap-2 -mt-0.5 mb-2 text-[12.5px] text-slate-400 min-w-0">
      <span className="shrink-0 text-[10px] uppercase tracking-wide text-brand-accent bg-brand-accent/10 border border-brand-accent/30 rounded-sm px-1.5">
        {t(`inbox.searchMatch.${match.field}`)}
      </span>
      <span className="truncate">
        <HighlightedText segments={match.snippet} />
      </span>
    </div>
  )
}
