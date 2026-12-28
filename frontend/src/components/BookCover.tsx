import { useState, type CSSProperties } from 'react'
import './BookCover.css'

interface BookCoverProps {
  title: string
  author: string | null
  coverUrl: string | null
  seed?: string
  size?: 'sm' | 'md' | 'lg'
  className?: string
  style?: CSSProperties
}

function getToneIndex(seed: string): number {
  let hash = 0
  for (let i = 0; i < seed.length; i += 1) {
    hash = (hash * 31 + seed.charCodeAt(i)) >>> 0
  }
  return hash % 8
}

export function BookCover({
  title,
  author,
  coverUrl,
  seed,
  size = 'md',
  className = '',
  style,
}: BookCoverProps) {
  const [failedUrl, setFailedUrl] = useState<string | null>(null)
  const showImage = Boolean(coverUrl) && failedUrl !== coverUrl
  const toneIndex = getToneIndex(seed ?? title)
  const sizeClass = size === 'md' ? '' : `book-cover-frame--${size}`

  return (
    <div
      className={`book-cover-frame ${sizeClass} ${className}`.trim()}
      style={style}
    >
      {showImage ? (
        <img
          src={coverUrl!}
          alt={`Cover of ${title}`}
          className="book-cover-img"
          loading="lazy"
          onError={() => setFailedUrl(coverUrl)}
        />
      ) : (
        <div
          className={`book-cover-fallback book-cover-tone-${toneIndex}`}
          aria-hidden="true"
        >
          <span className="book-cover-fallback-rule" />
          <div className="book-cover-fallback-top">
            <span>EPUB</span>
          </div>
          <span className="book-cover-fallback-title">{title}</span>
          <span className="book-cover-fallback-author">
            {author?.trim() || 'Unknown author'}
          </span>
        </div>
      )}
    </div>
  )
}
