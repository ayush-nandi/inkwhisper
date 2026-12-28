import { formatLanguageOption } from '../lib/languages'
import type { SupportedLanguage } from '../services/books'
import './LanguageSelector.css'

interface LanguageSelectorProps {
  value: string
  languages: SupportedLanguage[]
  onChange: (code: string) => void
  disabled?: boolean
  ariaLabel?: string
  id?: string
}

export function LanguageSelector({
  value,
  languages,
  onChange,
  disabled = false,
  ariaLabel = 'Response language',
  id,
}: LanguageSelectorProps) {
  return (
    <div className="lang-selector">
      <select
        id={id}
        className="lang-select"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        disabled={disabled}
        aria-label={ariaLabel}
      >
        {languages.map((lang) => (
          <option key={lang.code} value={lang.code}>
            {formatLanguageOption(lang)}
          </option>
        ))}
      </select>
      <span className="lang-select-caret" aria-hidden="true">
        <svg width="11" height="11" viewBox="0 0 12 12" fill="none">
          <path
            d="M3 4.5l3 3 3-3"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      </span>
    </div>
  )
}
