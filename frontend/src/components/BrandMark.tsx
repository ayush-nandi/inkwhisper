interface BrandMarkProps {
  size?: number
  className?: string
}

/**
 * Geometric open-book mark inspired by archival spine and fanning leaves.
 * Scales crisply from 16px favicon to display headers.
 */
export function BrandMark({ size = 24, className = '' }: BrandMarkProps) {
  return (
    <svg
      className={`brand-mark ${className}`.trim()}
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      aria-hidden="true"
      focusable="false"
    >
      <path
        d="M8.5 5v22"
        stroke="currentColor"
        strokeWidth="2.1"
        strokeLinecap="square"
      />
      <path
        d="M8.5 9.2L19.5 5.2v16.6L8.5 26"
        stroke="var(--accent, #A6382D)"
        strokeWidth="1.85"
        strokeLinejoin="round"
      />
      <path
        d="M8.5 12.2H24v13.8H8.5"
        stroke="currentColor"
        strokeWidth="1.85"
        strokeLinejoin="round"
      />
    </svg>
  )
}
